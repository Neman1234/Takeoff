"""Performs one command at a time on a single thread that owns UI Automation."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable

from ..grammar import GRID, POINTING, Command
from ..safety import Target
from . import win32
from .apps import Apps, OpenError

DRIFT_PX = 30  # pointer movement that counts as the user taking over
GLIDE_S = 0.2  # how long the drawn cursor takes to reach its target
KEY_PACE_S = 0.012  # faster than this and some apps drop or repeat characters


class Stopped(Exception):
    pass


class UIAError(RuntimeError):
    """A control is gone or cannot do what was asked."""


class Halt:
    """Stop and pause switches for one task, checked between the smallest steps."""

    def __init__(self):
        self._stop = threading.Event()
        self._go = threading.Event()
        self._go.set()

    def stop(self) -> None:
        self._stop.set()
        self._go.set()

    def pause(self) -> None:
        self._go.clear()

    def resume(self) -> None:
        self._go.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def paused(self) -> bool:
        return not self._go.is_set()

    def check(self) -> None:
        self._go.wait()
        if self._stop.is_set():
            raise Stopped

    def sleep(self, seconds: float) -> None:
        if self._stop.wait(seconds):
            raise Stopped
        self.check()


@dataclass
class Job:
    """Where and how a command runs."""

    mode: str
    hwnd: int  # the target window
    halt: Halt
    direct: bool = False  # the user said exactly this command
    pointer: tuple[int, int] | None = None  # where the pointer was when they said it
    bounds: tuple[int, int, int, int] = (0, 0, 1, 1)  # the captured monitor


@dataclass
class Pointer:
    """Where Takeoff last put the pointer, so that other movement is the user's."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    expected: tuple[int, int] | None = None

    def move(self, x: int, y: int) -> None:
        with self.lock:
            win32.move(x, y)
            self.expected = win32.cursor()

    def glide(self, x: int, y: int, halt: Halt) -> None:
        """Move visibly, in up to a quarter of a second. Gives way at once if the
        user moves the mouse; the keys thread then stops the task."""
        x0, y0 = win32.cursor()
        distance = max(abs(x - x0), abs(y - y0))
        steps = max(1, min(25, distance // 25))
        for i in range(1, steps + 1):
            halt.check()
            if self.drift() > DRIFT_PX:
                raise Stopped
            t = i / steps
            t = t * t * (3 - 2 * t)  # ease in and out
            self.move(round(x0 + (x - x0) * t), round(y0 + (y - y0) * t))
            if i < steps:
                time.sleep(0.01)

    def reset(self) -> None:
        with self.lock:
            self.expected = win32.cursor()

    def drift(self) -> int:
        with self.lock:
            if self.expected is None:
                return 0
            x, y = win32.cursor()
            return max(abs(x - self.expected[0]), abs(y - self.expected[1]))


class Executor:
    def __init__(self, on_point: Callable[[int, int], None] = lambda x, y: None):
        self.on_point = on_point  # moves the drawn cursor
        self.shown_at: tuple[int, int] | None = None  # where this task last drew it
        self.pointer = Pointer()
        self.apps = Apps()
        self.esc_sent_at = 0.0  # so our own Esc never counts as the emergency stop
        self._pool = ThreadPoolExecutor(1, "actor", self._init)

    def _init(self) -> None:
        from .uia import Automation

        self.ui = Automation()

    async def call(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    # --- everything below runs on the actor thread -------------------------

    def snapshot(self, hwnd: int) -> dict:
        elements = self.ui.snapshot(hwnd)
        return {"window": win32.title(hwnd), "process": win32.process_name(hwnd),
                "elements": [e.wire() for e in elements]}

    def _pixel(self, cmd: Command, job: Job) -> tuple[int, int]:
        if cmd.x is None:
            return job.pointer or win32.cursor()
        return self._scale(cmd.x, cmd.y, job)

    @staticmethod
    def _scale(x: int, y: int, job: Job) -> tuple[int, int]:
        left, top, right, bottom = job.bounds
        return (left + min(x * (right - left) // GRID, right - left - 1),
                top + min(y * (bottom - top) // GRID, bottom - top - 1))

    def inspect(self, cmd: Command, job: Job) -> Target:
        """What this command would land on, for the safety gate."""
        if cmd.verb in POINTING or cmd.verb == "drag":
            if cmd.element is not None:
                return self.ui.target(self.ui.get(cmd.element), job.hwnd)
            x, y = self._pixel(cmd, job)
            return self.ui.target(self.ui.at(x, y), win32.window_at(x, y))
        if cmd.verb == "type" and cmd.element is not None:
            return self.ui.target(self.ui.get(cmd.element), job.hwnd)
        if cmd.verb in ("type", "press"):
            if job.mode == "background":
                self._to_front(job)  # so the control judged is the one that gets the keys
            hwnd = self._hwnd(job)
            return self.ui.target(self.ui.focused_in(hwnd), hwnd)
        return Target()

    @staticmethod
    def _hwnd(job: Job) -> int:
        """Drive follows the foreground window; Background stays on its own."""
        if job.mode != "drive":
            return job.hwnd
        front = win32.foreground()
        return front if front and win32.pid(front) != os.getpid() else job.hwnd

    def perform(self, cmd: Command, job: Job, seen: Target) -> str:
        """Do it. Returns a note for the planner; raises on failure."""
        job.halt.check()
        if cmd.verb == "open":
            note = self._open(cmd, job)
            self.hover(job)
            return note
        # Something may have changed while the user was reading a confirmation.
        now = self.inspect(cmd, job)
        if (now.process, now.password) != (seen.process, seen.password) or (
                cmd.verb in POINTING and now.name != seen.name):
            raise RuntimeError("the screen changed; look again")
        job.halt.check()
        if job.mode == "drive":
            return self._drive(cmd, job)
        return self._background(cmd, job)

    def _own(self, x: int, y: int) -> bool:
        return win32.pid(win32.window_at(x, y)) == os.getpid()

    def move_key(self, cmd: Command, job: Job) -> None:
        """An arrow key in a game. The safety rules allow these on any control,
        so the slow reading of what is focused is skipped."""
        job.halt.check()
        if job.mode == "drive":
            self._ensure_front(job)
        else:
            self._to_front(job)
            self.hover(job)
        self._press(cmd.keys)

    # Drive: real mouse and keyboard.

    def _drive(self, cmd: Command, job: Job) -> str:
        if cmd.verb in POINTING:
            x, y = self._element_point(cmd, job) if cmd.element is not None else self._pixel(cmd, job)
            if self._own(x, y):
                raise RuntimeError("that spot is covered by Takeoff's own window")
            if (x, y) != win32.cursor():
                self.pointer.glide(x, y, job.halt)
                time.sleep(0.015)
            job.halt.check()
            win32.button("right" if cmd.verb == "right" else "left")
            if cmd.verb == "double":
                win32.button("left")
        elif cmd.verb == "type":
            self._drive_type(cmd, job)
        elif cmd.verb == "press":
            self._ensure_front(job)
            self._press(cmd.keys)
        elif cmd.verb == "scroll":
            if cmd.x is not None:
                self.pointer.glide(*self._pixel(cmd, job), job.halt)
            elif not job.direct:
                left, top, right, bottom = win32.rect(self._hwnd(job))
                self.pointer.glide((left + right) // 2, (top + bottom) // 2, job.halt)
            for _ in range(abs(cmd.amount)):
                job.halt.check()
                win32.wheel(1 if cmd.amount > 0 else -1)
                time.sleep(0.008)
        elif cmd.verb == "drag":
            self._drag(cmd, job)
        return ""

    def _element_point(self, cmd: Command, job: Job) -> tuple[int, int]:
        x, y = self.ui.get(cmd.element).center
        owner = win32.pid(job.hwnd)
        if win32.pid(win32.window_at(x, y)) != owner:
            win32.activate(job.hwnd)
            x, y = self.ui.get(cmd.element).center
            if win32.pid(win32.window_at(x, y)) != owner:
                raise RuntimeError(f"control #{cmd.element} is covered by another window")
        return x, y

    def _ensure_front(self, job: Job) -> None:
        front = win32.foreground()
        if (not front or win32.pid(front) == os.getpid()) and not win32.activate(job.hwnd):
            raise RuntimeError("the target window did not come to the front")

    def _press(self, keys: tuple[str, ...]) -> None:
        if "esc" in keys:
            self.esc_sent_at = time.monotonic()
        win32.press(keys)

    def _drive_type(self, cmd: Command, job: Job) -> None:
        if cmd.element is not None:
            e = self.ui.get(cmd.element)
            self._drive(Command("click", element=cmd.element), job)
            time.sleep(0.04)
            if e.role in ("edit", "combobox"):
                win32.press(("ctrl", "a"))
        else:
            self._ensure_front(job)
        self._type_text(cmd.text, job)

    def _type_text(self, text: str, job: Job) -> None:
        front = win32.foreground()
        deadline = time.monotonic() + 1.0
        while win32.modifiers_held():  # Ctrl may still be down from the talk keys
            if time.monotonic() > deadline:
                raise RuntimeError("a modifier key is held down")
            job.halt.sleep(0.01)
        for ch in text:
            job.halt.check()
            if win32.foreground() != front:
                raise RuntimeError("another window came to the front while typing")
            win32.type_char(ch)
            time.sleep(KEY_PACE_S)

    def _drag(self, cmd: Command, job: Job) -> None:
        x1, y1 = self._scale(cmd.x, cmd.y, job)
        x2, y2 = self._scale(cmd.x2, cmd.y2, job)
        if self._own(x1, y1) or self._own(x2, y2):
            raise RuntimeError("that spot is covered by Takeoff's own window")
        down, up = win32.BUTTONS["left"]
        self.pointer.move(x1, y1)
        time.sleep(0.03)
        win32.mouse(down)
        try:
            for i in range(1, 21):
                job.halt.check()
                self.pointer.move(x1 + (x2 - x1) * i // 20, y1 + (y2 - y1) * i // 20)
                time.sleep(0.012)
            time.sleep(0.05)
        finally:
            win32.mouse(up)

    # Own cursor (background): Takeoff's drawn cursor shows where it acts, and the
    # action goes through accessibility. Where an app only takes real input, the
    # user's pointer is borrowed for an instant and put back.

    def hover(self, job: Job) -> None:
        """Keep the drawn cursor on the window being worked in, for steps that
        have no spot of their own (opening things, pressing keys, thinking)."""
        if job.mode != "background" or not win32.user32.IsWindow(job.hwnd):
            return
        left, top, right, bottom = win32.rect(job.hwnd)
        if right <= left or bottom <= top or left <= -30000:  # nothing visible, or minimized
            return
        if self.shown_at and left <= self.shown_at[0] < right and top <= self.shown_at[1] < bottom:
            return  # already there
        self._point((left + right) // 2, (top + bottom) // 2)

    def _point(self, x: int, y: int) -> None:
        self.shown_at = (x, y)
        self.on_point(x, y)

    def _show(self, x: int, y: int, job: Job) -> None:
        self._point(x, y)
        job.halt.sleep(GLIDE_S)

    @contextmanager
    def _borrow(self, job: Job):
        deadline = time.monotonic() + 3
        while win32.buttons_held():  # never cut into the user's own click or drag
            if time.monotonic() > deadline:
                raise RuntimeError("the user is holding a mouse button")
            job.halt.sleep(0.02)
        home = win32.cursor()
        try:
            yield
        finally:
            win32.move(*home)

    def _to_front(self, job: Job) -> None:
        front = win32.foreground()
        if front != job.hwnd and win32.pid(front) != win32.pid(job.hwnd) and not win32.activate(job.hwnd):
            raise RuntimeError("the target window did not come to the front")

    def _real_click(self, cmd: Command, x: int, y: int, job: Job) -> None:
        if not job.direct and win32.pid(win32.window_at(x, y)) != win32.pid(job.hwnd):
            self._to_front(job)
            if win32.pid(win32.window_at(x, y)) != win32.pid(job.hwnd):
                raise RuntimeError("another window covers that spot")
        with self._borrow(job):
            win32.move(x, y)
            time.sleep(0.01)
            win32.button("right" if cmd.verb == "right" else "left")
            if cmd.verb == "double":
                win32.button("left")
            time.sleep(0.01)

    def _background(self, cmd: Command, job: Job) -> str:
        if cmd.verb in POINTING:
            e = self.ui.get(cmd.element) if cmd.element is not None else None
            x, y = e.center if e else self._pixel(cmd, job)
            if self._own(x, y):
                raise RuntimeError("that spot is covered by Takeoff's own window")
            self._show(x, y, job)
            if cmd.verb == "click":
                if e is None and (job.direct or win32.pid(win32.window_at(x, y)) == win32.pid(job.hwnd)):
                    e = self.ui.at(x, y)
                # Clicking into text places the caret, which needs a real click.
                if e is not None and e.pressable:
                    self.ui.invoke(e)
                    return ""
                if e is not None and e.disabled:
                    raise RuntimeError(f'"{e.name}" is disabled')
            self._real_click(cmd, x, y, job)
        elif cmd.verb == "type":
            if cmd.element is not None:
                e = self.ui.get(cmd.element)
                self._show(*e.center, job)
                try:
                    self.ui.set_value(e, cmd.text)
                    return ""
                except UIAError:
                    if e.disabled:
                        raise
                self._real_click(Command("click"), *e.center, job)
                if e.role in ("edit", "combobox"):
                    win32.press(("ctrl", "a"))
            self._to_front(job)
            self.hover(job)
            self._type_text(cmd.text, job)
        elif cmd.verb == "press":
            self._to_front(job)
            self.hover(job)
            self._press(cmd.keys)
        elif cmd.verb == "scroll":
            self._scroll(cmd, job)
        elif cmd.verb == "drag":
            self._show(*self._scale(cmd.x, cmd.y, job), job)
            self._to_front(job)
            with self._borrow(job):
                self._point(*self._scale(cmd.x2, cmd.y2, job))
                self._drag(cmd, job)
        return ""

    def _scroll(self, cmd: Command, job: Job) -> None:
        if job.direct:  # at the user's pointer, which does not move
            for _ in range(abs(cmd.amount)):
                job.halt.check()
                win32.wheel(1 if cmd.amount > 0 else -1)
                time.sleep(0.008)
            return
        left, top, right, bottom = win32.rect(job.hwnd)
        x, y = self._pixel(cmd, job) if cmd.x is not None else ((left + right) // 2, (top + bottom) // 2)
        self._show(x, y, job)
        if cmd.x is None:
            try:
                self.ui.scroll(self.ui.focused_in(job.hwnd), job.hwnd, cmd.amount)
                return
            except UIAError:
                pass
        if win32.pid(win32.window_at(x, y)) != win32.pid(job.hwnd):
            self._to_front(job)
        with self._borrow(job):
            win32.move(x, y)
            for _ in range(abs(cmd.amount)):
                win32.wheel(1 if cmd.amount > 0 else -1)
                time.sleep(0.008)

    def _open(self, cmd: Command, job: Job) -> str:
        shown, path = self.apps.resolve(cmd.text)
        before, front = set(win32.top_windows()), win32.foreground()
        try:
            os.startfile(path, "open", "", None, 1 if job.mode == "drive" else 4)
        except OSError as e:
            raise OpenError(f"could not open {shown}: {e.strerror or e}") from None
        started = time.monotonic()
        limit = 2.5 if path.startswith(("http", "mailto")) else 6.0
        while (elapsed := time.monotonic() - started) < limit:
            job.halt.sleep(0.05)
            now = win32.foreground()
            new = [h for h in win32.top_windows() if h not in before and win32.pid(h) != os.getpid()]
            named = [h for h in win32.top_windows() if shown.lower() in win32.title(h).lower()]
            if now != front and now and win32.pid(now) != os.getpid() and win32.title(now):
                job.hwnd = now
                break
            if new and win32.title(new[0]):
                job.hwnd = new[0]
                break
            if elapsed > 1.2 and named:  # it was already open
                job.hwnd = named[0]
                break
        else:
            if not path.startswith(("http", "mailto")):
                return f"started {shown}, but no window has appeared yet"
        if job.mode == "drive" and job.hwnd and win32.foreground() != job.hwnd:
            win32.activate(job.hwnd)
        return f"opened {shown}"
