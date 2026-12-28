"""Performs one command at a time on a single thread that owns UI Automation."""

from __future__ import annotations

import asyncio
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import quote

from ..grammar import GRID, POINTING, Command
from ..safety import BROWSERS, SEARCH_FIELD, Target
from . import clipboard, win32
from .apps import Apps, OpenError, open_in_new_window
from .document import to_html
from .presence import Presence

DRIFT_PX = 30  # pointer movement that counts as the user taking over
GLIDE_S = 0.2  # how long the drawn cursor takes to reach its target
PAUSE_S = 4.0  # the user counts as busy until this long after their last input
MAX_WAIT_S = 600.0  # how long to wait for a busy user
RECENT_S = 10.0  # a user this recently active gets the keyboard back between looks
KEY_PACE_S = 0.012  # faster than this and some apps drop or repeat characters


NEW_DOC = "https://docs.google.com/document/create?title="
DOC_WAIT_S = 30.0
_DOCS_TITLE = re.compile(r"(?: - Google Docs)\b")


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
    bounds: tuple[int, int, int, int] = (0, 0, 1, 1)  # the monitor in the last screenshot
    seen: tuple[int, tuple[int, int, int, int]] | None = None  # the window and where it was in that screenshot
    known: set[int] = field(default_factory=set)  # windows that were there at the last look
    own: bool = False  # the window was opened by this task, so it is not one the user works in
    web: bool = False  # it works in Takeoff's own browser now, not in `hwnd`
    before: int = 0  # the window to go back to when this one closes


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
        self.on_wait: Callable[[], None] = lambda: None  # told when a step waits for the user
        self.presence = Presence()
        self.loan: tuple[int, Job] | None = None  # the user's window the keyboard was taken from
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
        x = left + min(x * (right - left) // GRID, right - left - 1)
        y = top + min(y * (bottom - top) // GRID, bottom - top - 1)
        if job.seen and job.seen[0] == job.hwnd:
            # The window may have been moved, even to another monitor, or resized since the screenshot.
            old, new = job.seen[1], win32.rect(job.hwnd)
            if new != old and old[0] <= x < old[2] and old[1] <= y < old[3] and new[2] > new[0] and new[3] > new[1]:
                x = new[0] + (x - old[0]) * (new[2] - new[0]) // (old[2] - old[0])
                y = new[1] + (y - old[1]) * (new[3] - new[1]) // (old[3] - old[1])
        return x, y

    # Sharing the PC with the user, who may be working in another window.

    @staticmethod
    def _elsewhere(front: int, job: Job) -> bool:
        """`front` is a window of the user's that this task is not about."""
        return bool(front and not win32.same_window(front, job.hwnd) and win32.pid(front) != os.getpid()
                    and not win32.is_taskbar(front))

    def _ready(self, job: Job) -> None:
        """Not while the window is being dragged; and back from the taskbar."""
        while win32.moving(job.hwnd):
            job.halt.sleep(0.03)
        if job.mode == "background" and win32.user32.IsIconic(job.hwnd):
            self._to_front(job)

    def _turn(self, job: Job) -> None:
        """Wait for a pause before taking the keyboard or pointer from the user."""
        if job.direct:
            return
        deadline, told = time.monotonic() + MAX_WAIT_S, False
        while self._elsewhere(win32.foreground(), job) and (self.presence.idle() < PAUSE_S or win32.buttons_held()):
            if time.monotonic() > deadline:
                raise RuntimeError("the user is busy in another window")
            if not told:
                told = True
                self.on_wait()
            job.halt.sleep(0.05)

    def _lend(self, front: int, job: Job) -> None:
        if not self.loan and not job.direct and self._elsewhere(front, job):
            self.loan = (front, job)

    def give_back(self) -> None:
        """Return the keyboard to the window it was taken from, unless the user
        has gone somewhere else meanwhile."""
        loan, self.loan = self.loan, None
        for _ in range(10):  # no window is in front for a moment during a change
            if not loan or win32.foreground():
                break
            time.sleep(0.01)
        if loan and win32.user32.IsWindow(loan[0]) and not win32.user32.IsIconic(loan[0]) \
                and win32.same_window(win32.foreground(), loan[1].hwnd):
            win32.activate(loan[0])

    def between_steps(self) -> None:
        """While Takeoff thinks, and when it is done, a user who is around gets the keyboard."""
        if self.loan and self.presence.idle() < RECENT_S:
            self.give_back()

    def user_did(self, what: str) -> None:
        """Called from the keys thread as soon as the user does something."""
        if not self.loan or not what:
            return
        if what == "key":
            self.give_back()
        elif what == "button" and win32.same_window(win32.window_at(*win32.cursor()), self.loan[1].hwnd):
            self.loan = None  # they chose this window themselves

    def inspect(self, cmd: Command, job: Job) -> Target:
        """What this command would land on, for the safety gate."""
        if job.mode != "dry-run" and cmd.verb not in ("open", "document"):
            self._ready(job)
        if cmd.verb in POINTING or cmd.verb == "drag":
            if cmd.element is not None:
                return self.ui.target(self.ui.get(cmd.element), job.hwnd)
            x, y = self._pixel(cmd, job)
            if job.mode == "background" and not job.direct and self._covered(x, y, job):
                self._to_front(job)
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
        if cmd.verb == "document":
            return self._document(cmd, job)
        # Something may have changed while the user was reading a confirmation.
        now = self.inspect(cmd, job)
        if (now.process, now.password) != (seen.process, seen.password) or (
                cmd.verb in POINTING and now.name != seen.name):
            raise RuntimeError("the screen changed; look again")
        job.halt.check()
        if job.mode == "drive":
            return self._drive(cmd, job)
        return self._background(cmd, job)

    def _covered(self, x: int, y: int, job: Job) -> bool:
        left, top, right, bottom = win32.rect(job.hwnd)
        return (left <= x < right and top <= y < bottom and not self._own(x, y)
                and not win32.same_window(win32.window_at(x, y), job.hwnd))

    def _own(self, x: int, y: int) -> bool:
        return win32.pid(win32.window_at(x, y)) == os.getpid()

    def move_key(self, cmd: Command, job: Job) -> None:
        """An arrow key in a game. The safety rules allow these on any control,
        so the slow reading of what is focused is skipped."""
        job.halt.check()
        self._ready(job)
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
        if not win32.same_window(win32.window_at(x, y), job.hwnd):
            win32.activate(job.hwnd)
            x, y = self.ui.get(cmd.element).center
            if not win32.same_window(win32.window_at(x, y), job.hwnd):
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
            if job.mode == "background" and not job.direct:
                self._to_front(job)  # carry on where it left off if the user took over
            elif win32.foreground() != front:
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
        if win32.same_window(win32.foreground(), job.hwnd) and not win32.user32.IsIconic(job.hwnd):
            return
        self._turn(job)
        front = win32.foreground()
        if not win32.activate(job.hwnd) and not win32.same_window(win32.foreground(), job.hwnd):
            raise RuntimeError("the target window did not come to the front")
        self._lend(front, job)

    def _real_click(self, cmd: Command, where: Callable[[], tuple[int, int]], job: Job) -> None:
        self._turn(job)  # a click also brings the window to the front
        self._ready(job)
        front = win32.foreground()
        x, y = where()  # only now: the window may have moved during the wait
        if not job.direct and not win32.same_window(win32.window_at(x, y), job.hwnd):
            self._to_front(job)
            x, y = where()
            if not win32.same_window(win32.window_at(x, y), job.hwnd):
                raise RuntimeError("another window covers that spot")
        with self._borrow(job):
            win32.move(x, y)
            time.sleep(0.01)
            win32.button("right" if cmd.verb == "right" else "left")
            if cmd.verb == "double":
                win32.button("left")
            time.sleep(0.01)
        self._lend(front, job)

    def _spot(self, cmd: Command, job: Job) -> tuple[int, int]:
        return self.ui.get(cmd.element).center if cmd.element is not None else self._pixel(cmd, job)

    def _background(self, cmd: Command, job: Job) -> str:
        if cmd.verb in POINTING:
            e = self.ui.get(cmd.element) if cmd.element is not None else None
            x, y = e.center if e else self._pixel(cmd, job)
            if self._own(x, y):
                raise RuntimeError("that spot is covered by Takeoff's own window")
            self._show(x, y, job)
            if cmd.verb == "click":
                if e is None and (job.direct or win32.same_window(win32.window_at(x, y), job.hwnd)):
                    e = self.ui.at(x, y)
                # Clicking into text places the caret, which needs a real click.
                if e is not None and e.pressable:
                    self.ui.invoke(e)
                    return ""
                if e is not None and e.disabled:
                    raise RuntimeError(f'"{e.name}" is disabled')
            self._real_click(cmd, lambda: self._spot(cmd, job), job)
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
                self._real_click(Command("click"), lambda: self._spot(cmd, job), job)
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
            self._to_front(job)
            self._show(*self._scale(cmd.x, cmd.y, job), job)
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
        def where() -> tuple[int, int]:
            left, top, right, bottom = win32.rect(job.hwnd)
            return self._pixel(cmd, job) if cmd.x is not None else ((left + right) // 2, (top + bottom) // 2)

        self._show(*where(), job)
        if cmd.x is None:
            try:
                self.ui.scroll(self.ui.focused_in(job.hwnd), job.hwnd, cmd.amount)
                return
            except UIAError:
                pass
        self._turn(job)
        if not win32.same_window(win32.window_at(*where()), job.hwnd):
            self._to_front(job)
        with self._borrow(job):
            win32.move(*where())
            for _ in range(abs(cmd.amount)):
                win32.wheel(1 if cmd.amount > 0 else -1)
                time.sleep(0.008)

    # Google Docs: a new document in the browser, filled with one formatted paste.

    def _document(self, cmd: Command, job: Job) -> str:
        doc = cmd.doc or {}
        if not doc.get("body"):
            raise RuntimeError("there is no text to put in the document")
        page = to_html(doc["title"], doc["body"], doc["style"], doc["accent"])
        before = set(win32.top_windows())
        self._open(Command("open", text=NEW_DOC + quote(doc["title"], safe="")), job)
        self._wait_for_docs(job, " ".join(doc["title"].split()), before)
        self.hover(job)
        words = set(re.findall(r"\w{3,}", doc["body"].lower()))
        with clipboard.Borrowed() as board:
            for _ in range(8):  # the page may not take input yet
                # Whatever an earlier try left there is still selected, so this replaces it.
                board.put(page)
                self._to_front(job)
                win32.press(("ctrl", "v"))
                for wait in (0.8, 1.2):
                    job.halt.sleep(wait)
                    # Its own words, not just any: Ctrl+A can also select the menus of the page.
                    there = set(re.findall(r"\w{3,}", self._doc_text(job, board).lower()))
                    if len(words & there) >= len(words) * 0.8:
                        self._to_front(job)
                        win32.press(("ctrl", "home"))
                        return "the document is written, formatted and saved in Google Docs"
        raise RuntimeError("Google Docs did not take the text")

    def _doc_text(self, job: Job, board: clipboard.Borrowed) -> str:
        """The text in the document, by copying it."""
        self._to_front(job)
        win32.press(("ctrl", "a"))
        job.halt.sleep(0.15)
        self._to_front(job)
        before = clipboard.user32.GetClipboardSequenceNumber()
        win32.press(("ctrl", "c"))
        for _ in range(20):
            job.halt.sleep(0.05)
            if clipboard.user32.GetClipboardSequenceNumber() != before:
                job.halt.sleep(0.1)
                board.mine()
                return clipboard.text()
        return ""

    def _wait_for_docs(self, job: Job, name: str, before: set[int]) -> None:
        """Until the new document is open and its page, not the address bar, has the keyboard."""
        deadline = time.monotonic() + DOC_WAIT_S
        while not _DOCS_TITLE.search(win32.title(job.hwnd)):
            # Other windows may have opened at the same moment; the title tells which is ours.
            ours = [h for h in win32.top_windows() if (h not in before or job.mode == "drive")
                    and win32.title(h).startswith(name) and _DOCS_TITLE.search(win32.title(h))]
            if ours:
                job.hwnd, job.own = ours[0], True
                break
            if time.monotonic() > deadline:
                raise RuntimeError(
                    "Google Docs did not open. If it asks you to sign in, do that in your browser, then ask again")
            job.halt.sleep(0.1)
        self._to_front(job)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            e = self.ui.focused_in(job.hwnd)
            if e is not None and e.role == "edit" and not SEARCH_FIELD.search(e.name):
                break
            job.halt.sleep(0.1)

    def _open(self, cmd: Command, job: Job) -> str:
        shown, path = self.apps.resolve(cmd.text)
        before, front = set(win32.top_windows()), win32.foreground()
        old, started = job.hwnd, time.monotonic()
        apart = job.mode == "background" and open_in_new_window(path)
        if not apart:
            try:
                os.startfile(path, "open", "", None, 1 if job.mode == "drive" else 4)
            except OSError as e:
                raise OpenError(f"could not open {shown}: {e.strerror or e}") from None
        limit = 2.5 if path.startswith(("http", "mailto")) and not apart else 6.0
        while (elapsed := time.monotonic() - started) < limit:
            job.halt.sleep(0.05)
            now = win32.foreground()
            new = [h for h in win32.top_windows() if h not in before and win32.pid(h) != os.getpid()]
            named = [h for h in win32.top_windows() if shown.lower() in win32.title(h).lower()]
            if job.mode == "background":
                titled = [h for h in new if win32.title(h) and (not apart or win32.process_name(h) in BROWSERS)]
                if titled:
                    job.hwnd = titled[0]
                    break
                # A change of window counts only if the user did not make it.
                theirs = self.presence.active_at >= started
                if not apart and not theirs and now != front and now and win32.pid(now) != os.getpid() and win32.title(now):
                    job.hwnd = now
                    break
                if elapsed > 1.2 and named and not apart:  # it was already open
                    job.hwnd = next((h for h in named if h != front), named[0])
                    break
                continue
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
        if job.hwnd != old:
            job.own, job.before = job.hwnd not in before, old
        if job.mode == "background" and win32.same_window(win32.foreground(), job.hwnd):
            self._lend(front, job)
            self.between_steps()  # what opened must not catch the user's typing
        return f"opened {shown}"
