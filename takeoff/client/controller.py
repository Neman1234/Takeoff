"""Client logic: voice turns, instant commands, the safety gate and tasks.

Lives on its own asyncio thread. The HUD talks to it through `post`, and it
talks to the HUD through the callbacks in `Ui`.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from typing import Callable, Protocol

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from .. import protocol, safety
from ..config import Config, load_token
from ..grammar import Command, Rejected, parse_line
from ..instant import NO, RESUME, STOP, YES, Instant, word
from . import win32
from .audio import Mic, level
from .capture import Capture
from .executor import Executor, Halt, Job, Stopped
from .keys import Keys
from .tts import Speaker

log = logging.getLogger("takeoff.client")
IDLE, LISTENING, THINKING, ACTING, PAUSED = "Idle", "Listening", "Thinking", "Acting", "Paused"
MIN_HOLD_S = 0.25
CONFIRM_S = 45.0
ARROWS = {("up",), ("down",), ("left",), ("right",)}
PLAY_KEY_S = 0.1  # between moves, so a game takes in each one


class Ui(Protocol):
    def state(self, name: str) -> None: ...
    def message(self, text: str, error: bool = False) -> None: ...
    def latency(self, ms: int) -> None: ...
    def confirm(self, text: str) -> None: ...  # '' hides it
    def point(self, x: int, y: int) -> None: ...  # moves Takeoff's own cursor
    def level(self, value: float) -> None: ...  # how loud the voice is, 0-1
    def began(self, text: str) -> None: ...
    def step(self, verb: str, text: str, ok: bool) -> None: ...
    def ended(self, result: str, status: str) -> None: ...  # done, failed or stopped
    def make_way(self, hwnd: int) -> bool: ...  # stops covering this window; True if it was


def describe(cmd: Command, name: str = "") -> str:
    """A finished step in plain words. Never includes typed text."""
    name = " ".join((name or cmd.label).split())[:60]
    match cmd.verb:
        case "open":
            return f"Opened {cmd.text}"
        case "say":
            return cmd.text
        case "press":
            return f"Pressed {'+'.join(cmd.keys)}"
        case "type":
            return f"Typed {len(cmd.text)} characters" + (f" in {name}" if name else "")
        case "scroll":
            return f"Scrolled {'down' if cmd.amount > 0 else 'up'}"
        case "drag":
            return "Dragged an item"
    action = {"double": "Double-clicked", "right": "Right-clicked"}.get(cmd.verb, "Clicked")
    return f"{action} {name}" if name else f"{action} a spot on the screen"


def is_echo(heard: str, spoken: str) -> bool:
    """True when the microphone only picked up Takeoff's own voice."""
    a, b = (re.findall(r"[a-z0-9']+", t.lower()) for t in (heard, spoken))
    return bool(a) and len(a) >= 2 and sum(w in set(b) for w in a) / len(a) >= 0.75


class Controller:
    def __init__(self, cfg: Config, ui: Ui, mode: str, speak: bool):
        self.cfg, self.ui, self.mode, self.speak = cfg, ui, mode, speak
        self.loop = asyncio.new_event_loop()
        self.instant = Instant()
        self.executor = Executor(ui.point)
        self.capture = Capture(self._on_frame)
        self.keys = Keys(self.executor, lambda e: self.post(self._on_key, e))
        self.mic = Mic(self._on_audio, lambda e: self.post(self._on_mic, e))
        self.speaker = Speaker(lambda on: self.post(self._on_speech, on))
        self.ws = None
        self.out: asyncio.Queue = asyncio.Queue()
        self.job: Job | None = None
        self.task_id = ""
        self.task_text = ""
        self.task_n = 0
        self.commands: asyncio.Queue[dict] = asyncio.Queue()
        self.worker: asyncio.Task | None = None
        self.said = False  # something was spoken for this task
        self.on = ""  # the name of the control the last step landed on
        self.confirming: asyncio.Future | None = None
        self.talk_t = 0.0  # when the talk keys went down; 0 when up
        self.barged = False  # this utterance interrupted a spoken reply
        self.spoken = ""  # the reply that was interrupted
        self.released_t = 0.0  # start of the latency clock; 0 once reported
        self.pointer: tuple[int, int] | None = None
        self.warm: asyncio.Task | None = None  # control list read while the user talks
        self.warm_t = 0.0
        self.mic_lock = asyncio.Lock()
        self.background: set[asyncio.Task] = set()
        self._thread = threading.Thread(target=self._main, name="controller", daemon=True)

    # --- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        for thread in (self._thread, self.capture, self.keys, self.speaker):
            thread.start()

    def close(self) -> None:
        self.post(self.stop_all, "")
        self.keys.stop()
        self.capture.stop()
        self.speaker.close()
        self.post(self.loop.stop)
        self._thread.join(3)
        self.mic.close()
        self.executor.close()

    def post(self, fn: Callable, *args) -> None:
        """Run on the controller thread, from any thread."""
        try:
            self.loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:
            pass  # shutting down

    def spawn(self, coro) -> asyncio.Task:
        task = self.loop.create_task(coro)
        self.background.add(task)
        task.add_done_callback(self._reap)
        return task

    def _reap(self, task: asyncio.Task) -> None:
        self.background.discard(task)
        if not task.cancelled() and (e := task.exception()):
            log.error("client job failed", exc_info=e)
            self.ui.message(f"Internal error: {type(e).__name__}", True)
            self.stop_all("")

    def _main(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.ui.state(IDLE)
        self.spawn(asyncio.to_thread(self.mic.prepare))
        self.spawn(self.executor.call(lambda: None))  # loads UI Automation now, not on the first command
        self.spawn(self._connection())
        self.loop.run_forever()
        for task in list(self.background):
            task.cancel()
        self.loop.run_until_complete(asyncio.gather(*self.background, return_exceptions=True))
        self.loop.close()

    # --- wire ----------------------------------------------------------------

    def send(self, kind: str, **data) -> None:
        self._put(protocol.pack(kind, **data))

    def _put(self, message) -> None:
        if self.ws is not None:
            self.out.put_nowait(message)

    def _on_frame(self, jpeg: bytes) -> None:  # capture thread
        self.post(self._put, protocol.FRAME + jpeg)

    def _on_audio(self, block: bytes) -> None:  # audio thread
        self.post(self._put, protocol.AUDIO + block)
        self.ui.level(max(0.0, min(1.0, (level(block) + 52) / 34)))

    async def _connection(self) -> None:
        url = f"ws://127.0.0.1:{self.cfg.port}{protocol.PATH}"
        misses = 0
        while True:
            try:
                async with connect(url, max_size=protocol.MAX_MESSAGE, compression=None, proxy=None) as ws:
                    await ws.send(protocol.pack("hello", token=load_token()))
                    self.out = asyncio.Queue()
                    self.ws, misses = ws, 0
                    writer = self.spawn(self._write(ws))
                    try:
                        self.spawn(asyncio.to_thread(self.capture.refresh))
                        async for raw in ws:
                            self._on_brain(protocol.unpack(raw))
                    finally:
                        writer.cancel()
            except ConnectionClosed as e:
                if e.rcvd and e.rcvd.code == 1008:  # some other user's or program's brain
                    self.ws = None
                    self.ui.message(f"Port {self.cfg.port} is used by a different brain. Set TAKEOFF_PORT in .env.", True)
                    await asyncio.sleep(5)
                    continue
            except (OSError, WebSocketException, TimeoutError):
                pass
            if self.ws is not None:
                self.ws = None
                self.stop_all("The brain stopped. Reconnecting.")
            misses += 1
            if misses == 40:
                self.ui.message("Cannot reach the brain. See ~/.takeoff/takeoff.log", True)
            await asyncio.sleep(0.1 if misses < 50 else 2.0)

    async def _write(self, ws) -> None:
        try:
            while True:
                await ws.send(await self.out.get())
        except ConnectionClosed:
            pass

    def _on_brain(self, m: dict) -> None:
        kind = m["type"]
        if kind == "ready":
            if m["missing_key"]:
                self.ui.message(f"Add {m['missing_key']} to .env, then restart. Instant commands already work.", True)
            else:
                self.ui.message("Hold Ctrl+Space and speak")
            return
        if kind == "transcript":
            self._on_transcript(m)
            return
        if m.get("task") != self.task_id or not self.task_id:
            return  # from a task that was stopped
        if kind in ("cmd", "observe"):
            self.commands.put_nowait(m)
        elif kind == "status":
            self.ui.message(m["text"])
        elif kind == "done":
            self.commands.put_nowait(m)  # after the last command
        elif kind == "error":
            self._finish(m["message"], error=True)

    # --- voice -----------------------------------------------------------------

    def _on_key(self, event: str) -> None:
        if event == "talk":
            self._talk()
        elif event == "release":
            self._release()
        elif event == "panic":
            self.stop_all("Stopped")
        elif event == "takeover":
            self.stop_all("Stopped: you moved the mouse")

    def _talk(self) -> None:
        self.spoken = self.speaker.text if self.speaker.speaking else ""
        self.speaker.cut()
        if self.job:
            self.job.halt.pause()
        self.talk_t = time.monotonic()
        self.barged = False
        self.keys.guard_mouse = False
        self.ui.state(LISTENING)
        self.send("audio.start")
        self.spawn(self._mic(self.mic.talk))
        self._prewarm()

    def _prewarm(self) -> None:
        """Read the screen while the user is still talking."""
        self.capture.active = True
        if not self.job and self.keys.window:
            self.capture.follow(self.keys.window)
            self.warm_t = time.monotonic()
            self.warm = self.spawn(self.executor.call(self.executor.snapshot, self.keys.window))

    def _release(self) -> None:
        held = time.monotonic() - self.talk_t
        if not self.talk_t:
            return
        self.talk_t = 0.0
        self.pointer = win32.cursor()
        if held < MIN_HOLD_S:
            self.send("audio.cancel")
            self.spawn(self._mic(self.mic.off))
            self._resume()
            return
        self.released_t = time.perf_counter()
        self.ui.state(THINKING)
        self.spawn(self._end_audio())

    async def _end_audio(self) -> None:
        await asyncio.sleep(0.08)  # the last syllable is still in the sound card
        if self.talk_t:
            return  # already talking again
        self.send("audio.end")
        await self._mic(self.mic.off)

    async def _mic(self, action: Callable[[], None]) -> None:
        async with self.mic_lock:
            if action == self.mic.off and self.talk_t:
                return
            try:
                await asyncio.to_thread(action)
            except Exception as e:
                log.warning("microphone: %s", e)
                self.ui.message("No microphone. Check Settings > Privacy & security > Microphone.", True)

    def _on_speech(self, on: bool) -> None:
        """Takeoff started or finished talking: listen for the user meanwhile."""
        if self.talk_t:
            return
        if on:
            self.spawn(self._mic(self.mic.listen))
        elif not self.barged:
            self.spawn(self._mic(self.mic.off))

    def _on_mic(self, event: str) -> None:
        if self.talk_t:
            return
        if event == "barge":
            self.barged = True
            self.spoken = self.speaker.text
            self.speaker.cut()
            if self.job:
                self.job.halt.pause()
            self.ui.state(LISTENING)
            # These blocks were queued behind this event, so the start marker
            # below is sent before any of the audio.
            self.send("audio.start")
            self._prewarm()
        elif event == "end":
            self.pointer = win32.cursor()
            self.released_t = time.perf_counter()
            self.ui.state(THINKING)
            self.send("audio.end")
            self.spawn(self._mic(self.mic.off))

    def _on_transcript(self, m: dict) -> None:
        if self.talk_t:
            return  # a newer utterance is being recorded
        barged, self.barged = self.barged, False
        if m["error"]:
            self.ui.message(m["error"], True)
            self._resume()
            return
        text = m["text"]
        log.info("speech to text: %s ms, %s", m["ms"], m["engine"])
        if not text or (barged and is_echo(text, self.spoken)):
            if not text and not barged:
                self.ui.message("I didn't catch that")
            self._resume()
            return
        self.hear(text)

    def hear(self, text: str) -> None:
        """One request, spoken or typed."""
        text = text.strip()
        if not text:
            return
        said = word(text)
        self.ui.message(f"“{text}”")
        if said in STOP and not (self.confirming and said in NO):
            self.stop_all("Stopped")
            return
        if self.confirming:
            if said in YES or said in NO:
                self.answer(said in YES)
                self._resume()
                return
            self.answer(False)  # they asked for something else instead
        if self.job and said in RESUME:
            self._resume()
            return
        command = self.instant.parse(text)
        self.stop_all("", quiet=True)
        if command is not None:
            self._begin(text, direct=True)
            self.worker = self.spawn(self._instant(command))
        elif self.ws is None:
            self._finish("The brain is not connected yet.", error=True)
        else:
            self._begin(text, direct=False)
            self.worker = self.spawn(self._task(text))

    def type_request(self, text: str) -> None:
        self.released_t = time.perf_counter()
        self.pointer = win32.cursor()
        self.hear(text)

    # --- running ---------------------------------------------------------------

    def _begin(self, text: str, direct: bool) -> None:
        self.task_n += 1
        self.task_id, self.task_text = f"t{self.task_n}", text
        self.commands = asyncio.Queue()
        self.said = False
        self.job = Job(self.mode, self.keys.window, Halt(), direct, self.pointer)
        self.capture.active = True
        self.executor.pointer.reset()
        self.executor.shown_at = None
        self.keys.guard_mouse = self.mode == "drive"
        self.ui.began(text)

    def _resume(self) -> None:
        """Carry on with what was paused, or go idle."""
        self.released_t = 0.0
        if self.job:
            self.executor.pointer.reset()
            # While a confirmation is open the user needs the mouse to answer it.
            self.keys.guard_mouse = self.job.mode == "drive" and not self.confirming
            self.job.halt.resume()
            self.ui.state(PAUSED if self.confirming else ACTING)
        else:
            self.capture.active = False
            self.ui.state(IDLE)

    def _clock(self) -> None:
        """Report the time from the end of speech to the first visible result."""
        if self.released_t:
            ms = round((time.perf_counter() - self.released_t) * 1000)
            self.released_t = 0.0
            self.ui.latency(ms)
            log.info("first result after %d ms", ms)

    async def _instant(self, command: Command) -> None:
        job = self.job
        self.ui.state(ACTING)
        ok, note = await self._execute(command, job, None)
        if self.job is job:
            self._record(command, ok)
            self._finish(note or command.public(), error=not ok)

    async def _task(self, text: str) -> None:
        """Ask the brain, then run its commands in order as they arrive."""
        job, task = self.job, self.task_id
        self.ui.state(THINKING)
        self.executor.hover(job)
        context = await self._context(job, first=True)
        self.send("task", task=task, text=text, mode=job.mode, context=context)
        broken = 0  # the turn in which a step failed
        while self.job is job:
            m = await self.commands.get()
            if m["type"] == "done":
                if job.mode == "dry-run":
                    self._finish("Dry run: nothing was changed. Choose Own cursor in Settings to do it for real.")
                    return
                self._finish(m["summary"] or ("Done" if not self.said else ""), speak=not self.said)
                return
            if m["type"] == "observe":
                await self._settle(job)
                self.ui.state(THINKING)
                self.send("context", task=task, context=await self._context(job))
                continue
            if m["turn"] == broken:
                ok, note = False, "skipped: an earlier step failed"
            else:
                try:
                    command = parse_line(m["line"])
                    ok, note = await self._execute(command, job, m.get("risk"))
                    if self.job is job:
                        self._record(command, ok)
                except Rejected as e:
                    ok, note = False, str(e)
                if not ok:
                    broken = m["turn"]
            self.send("ack", task=task, turn=m["turn"], id=m["id"], ok=ok, msg=note)

    def _record(self, cmd: Command, ok: bool) -> None:
        if cmd.acts or cmd.verb == "say":
            self.ui.step(cmd.verb, describe(cmd, self.on), ok)

    async def _execute(self, cmd: Command, job: Job, risk: float | None) -> tuple[bool, str]:
        """Safety gate, confirmation, then the action itself."""
        if cmd.verb == "say":
            self._clock()
            self.said = True
            self.ui.message(cmd.text)
            self._say(cmd.text)
            return True, ""
        if cmd.verb == "wait":
            await asyncio.sleep(cmd.amount / 1000)
            return True, ""
        job.bounds = self.capture.bounds
        self.on = ""
        try:
            if job.mode != "dry-run" and self.ui.make_way(job.hwnd):
                await asyncio.sleep(0.08)  # until the app is really the one on top
            await self._unpaused(job)
            if job.mode != "dry-run" and cmd.verb == "press" and cmd.keys in ARROWS and safety.playing(self.task_text):
                self.ui.state(ACTING)
                self.ui.message(cmd.public())
                await self.executor.call(self.executor.move_key, cmd, job)
                self._clock()
                log.info("did %s", cmd.public())
                await asyncio.sleep(PLAY_KEY_S)
                return True, ""
            target = await self.executor.call(self.executor.inspect, cmd, job)
            self.on = target.name if cmd.verb != "press" else ""
            verdict = safety.assess(cmd, target, self.task_text, risk)
            if verdict.action == safety.DENY:
                self.ui.message(f"Blocked: {verdict.reason}", True)
                return False, f"blocked: {verdict.reason}"
            if job.mode == "dry-run":
                self._clock()
                asks = " (would ask first)" if verdict.action == safety.CONFIRM else ""
                self.ui.message(f"Dry run: {cmd.public()}{asks}")
                return True, f"dry run: {cmd.public()}{asks}"
            if verdict.action == safety.CONFIRM and not await self._confirm(verdict.reason, job):
                return False, "declined by the user"
            if verdict.action == safety.CONFIRM and self.ui.make_way(job.hwnd):  # it came forward to ask
                await asyncio.sleep(0.08)
            self.ui.state(ACTING)
            self.ui.message(cmd.public())
            note = await self.executor.call(self.executor.perform, cmd, job, target)
            if cmd.verb == "open":
                self.ui.make_way(job.hwnd)  # show what was just opened
            self._clock()
            log.info("did %s", cmd.public())
            if cmd.verb == "press" and safety.playing(self.task_text):
                await asyncio.sleep(PLAY_KEY_S)
            return True, note
        except Stopped:
            return False, "stopped"
        except Exception as e:
            log.info("failed %s: %s", cmd.public(), e)
            return False, str(e) or type(e).__name__

    async def _unpaused(self, job: Job) -> None:
        while job.halt.paused and not job.halt.stopped:
            await asyncio.sleep(0.02)

    async def _confirm(self, reason: str, job: Job) -> bool:
        self._clock()
        self.confirming = self.loop.create_future()
        self.keys.guard_mouse = False  # the user is about to use the mouse to answer
        self.ui.state(PAUSED)
        self.ui.confirm(reason)
        self._say(f"Shall I {reason}?")
        try:
            allowed = await asyncio.wait_for(self.confirming, CONFIRM_S)
        except TimeoutError:
            allowed = False
        finally:
            self.confirming = None
            self.ui.confirm("")
        self.speaker.cut()
        if allowed and job is self.job:
            if job.mode == "drive":
                await self._mouse_at_rest()
            if job.mode == "drive" and win32.user32.IsWindow(job.hwnd):
                await self.executor.call(self.executor._ensure_front, job)
            self.executor.pointer.reset()
            self.keys.guard_mouse = job.mode == "drive"
        return allowed

    async def _mouse_at_rest(self) -> None:
        """Let the hand that clicked Allow come to rest before Drive uses the
        pointer, so that movement does not count as taking over."""
        last, still = win32.cursor(), 0
        for _ in range(40):
            await asyncio.sleep(0.05)
            now = win32.cursor()
            still = still + 1 if now == last else 0
            last = now
            if still >= 4:
                return

    def answer(self, allowed: bool) -> None:
        if self.confirming and not self.confirming.done():
            self.confirming.set_result(allowed)

    def _say(self, text: str) -> None:
        if self.speak:
            self.speaker.say(text)

    async def _settle(self, job: Job) -> None:
        """Wait until the screen has reacted and stopped changing."""
        if safety.playing(self.task_text):  # a game may never stop moving
            await asyncio.sleep(0.25)
            return
        start = time.monotonic()
        await asyncio.sleep(0.12)
        while (now := time.monotonic()) - start < 2.5:
            await self._unpaused(job)
            quiet = now - max(self.capture.changed_at, start)
            if quiet >= 0.25:
                return
            await asyncio.sleep(0.03)

    async def _context(self, job: Job, first: bool = False) -> dict:
        if job.mode == "drive" and not first:
            job.hwnd = self.keys.window or job.hwnd
        elif job.mode == "background" and not first:
            front = win32.foreground()
            if front and win32.pid(front) == win32.pid(job.hwnd):
                job.hwnd = front  # a dialog or second window of the same app
        self.capture.follow(job.hwnd)
        warm, self.warm = self.warm, None
        frame = asyncio.to_thread(self.capture.refresh)
        if first and warm and not warm.cancelled():
            # Read when the keys went down; the numbers still match self.ui.elements.
            _, context = await asyncio.gather(frame, warm)
            # Stale once the screen changed noticeably after the read began.
            if context["window"] == win32.title(job.hwnd) and self.capture.changed_at < self.warm_t + 0.5:
                return context
            return await self.executor.call(self.executor.snapshot, job.hwnd)
        _, context = await asyncio.gather(frame, self.executor.call(self.executor.snapshot, job.hwnd))
        return context

    # --- ending ------------------------------------------------------------------

    def _finish(self, text: str, error: bool = False, speak: bool = False) -> None:
        self._clock()
        worker = self.worker
        if self.job:
            self.ui.ended(text, "failed" if error else "stopped" if text.startswith("Stopped") else "done")
        self._clear()
        if worker and worker is not asyncio.current_task(self.loop):
            worker.cancel()
        if text:
            self.ui.message(text, error)
            if speak and not error:
                self._say(text)
        self.ui.state(IDLE)

    def _clear(self) -> None:
        if self.job:
            self.job.halt.stop()
        self.job = self.worker = None
        self.task_id = ""
        self.keys.guard_mouse = False
        self.capture.active = False
        self.answer(False)

    def stop_all(self, message: str, quiet: bool = False) -> None:
        """Emergency stop: no further input is sent after this returns, except to
        release a button or key that is already down."""
        worker = self.worker
        busy = self.job is not None
        if busy:
            self.ui.ended("", "stopped")
        self._clear()
        self.speaker.cut()
        if worker:
            worker.cancel()
        if busy:
            self.send("cancel")
        if quiet:
            return
        if self.talk_t:
            self.talk_t = 0.0
            self.send("audio.cancel")
        self.barged = False
        self.released_t = 0.0
        self.spawn(self._mic(self.mic.off))
        if message:
            self.ui.message(message)
        self.ui.state(IDLE)

    def set_mode(self, mode: str) -> None:
        if mode != self.mode:
            self.stop_all("")
            self.mode = mode
        self.ui.message({"dry-run": "Dry run: shows steps, changes nothing",
                         "background": "Own cursor: your mouse stays free",
                         "drive": "Drive: uses your mouse and keyboard"}[mode])

    def set_speak(self, on: bool) -> None:
        self.speak = on
        if not on:
            self.speaker.cut()
