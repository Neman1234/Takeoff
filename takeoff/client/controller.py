"""Client logic: voice turns, instant commands, the safety gate and tasks.

Lives on its own asyncio thread. The HUD talks to it through `post`, and it
talks to the HUD through the callbacks in `Ui`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import threading
import time
from typing import Callable, Protocol
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from .. import config, protocol, safety
from ..config import Config, load_token
from ..grammar import Command, Rejected, parse_line
from ..instant import NO, RESUME, STOP, YES, Instant, word
from . import win32
from .audio import Mic, level
from .capture import Capture
from .connectors import ConnectorError, Connectors, NeedsToken
from .executor import Executor, Halt, Job, Stopped
from .keys import Keys
from . import chesstalk, meeting, play2048, playchess, solver2048
from .play2048 import Eye, Player, Unplayable
from .tts import Speaker
from .voice import VOICES, LiveVoice
from .web import NEEDS_ACCOUNT, Web, WebError, is_search

log = logging.getLogger("takeoff.client")
IDLE, LISTENING, THINKING, ACTING, PAUSED = "Idle", "Listening", "Thinking", "Acting", "Paused"
MIN_HOLD_S = 0.25
CONFIRM_S = 45.0
LONG_CONFIRM_S = 600.0  # a long task may ask when the user is not looking
# In a call, everybody hears the answers, except about these.
PRIVATE = ("portfolio.", "github.", "teams.join", "teams.say", "teams.leave")
ARROWS = {("up",), ("down",), ("left",), ("right",)}
_KEEP_ON = re.compile(r"\b(?:keep|continue|carry on|resume|go on|back to|again|another|restart)\b", re.I)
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
    def connectors(self, error: str, needs_token: str) -> None: ...  # they changed
    def chess(self, text: str) -> None: ...  # said about the built-in game
    chess_open: bool  # its board is showing
    def make_way(self, hwnd: int) -> bool: ...  # stops covering this window; True if it was


def describe(cmd: Command, name: str = "") -> str:
    """A finished step in plain words. Never includes typed text."""
    name = " ".join((name or cmd.label).split())[:60]
    match cmd.verb:
        case "open":
            return f"Opened {cmd.text}"
        case "browse":
            return "Went on in Takeoff's browser" if cmd.text == "here" else f"Visited {urlsplit(cmd.text).hostname or cmd.text}"
        case "say":
            return cmd.text
        case "use":
            service, _, action = cmd.text.partition(".")
            about = f" ({' '.join(cmd.args[0].split())[:60]})" if cmd.args else ""
            return f"Used {service}: {action.replace('_', ' ')}{about}"
        case "document":
            return f"Wrote “{cmd.text}” in Google Docs"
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
    def __init__(self, cfg: Config, ui: Ui, mode: str, speak: bool, voice: str = ""):
        self.cfg, self.ui, self.mode, self.speak = cfg, ui, mode, speak
        self.loop = asyncio.new_event_loop()
        self.instant = Instant()
        self.connectors = Connectors()
        self.connectors.all["teams"].start = self._join_call
        self.call: meeting.Call | None = None  # the Teams call it is in
        self.found = ""  # what a connector returned for the last step
        self.web = Web(config.HOME / "browser")  # its own browser, for work on websites
        self.web.on_closed = self._browser_closed
        self.executor = Executor(ui.point)
        self.executor.on_wait = lambda: ui.message("Waiting for you to pause, so I don't get in your way")
        self.looking = False  # a screenshot is being taken for the planner
        self.game = 0  # the window of the last game, to go on with it later
        self.game_2048 = False  # that game was 2048
        self.chess = None  # the chess engine, once it was needed
        self.game_chess = False  # the last game was chess
        self.took_over = False  # 2048 was played here while the planner had the task
        self.capture = Capture(self._on_frame)
        self.keys = Keys(self.executor, lambda e: self.post(self._on_key, e))
        self.mic = Mic(self._on_audio, lambda e: self.post(self._on_mic, e))
        # The natural voice needs the Gemini key; other providers keep the Windows voice.
        self.voices = VOICES if cfg.provider == "gemini" and cfg.api_key else []
        names = [v["id"] for v in self.voices]
        live = LiveVoice(cfg.api_key, voice if voice in names else names[0]) if names else None
        self.live_voice = live
        self.speaker = Speaker(lambda on: self.post(self._on_speech, on), live)
        self.ws = None
        self.out: asyncio.Queue = asyncio.Queue()
        self.job: Job | None = None
        self.task_id = ""
        self.task_text = ""
        self.task_n = 0
        self.commands: asyncio.Queue[dict] = asyncio.Queue()
        self.worker: asyncio.Task | None = None
        self.said = False  # something was spoken for this task
        self.private = False  # it looked at something that only the user should hear about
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
        if self.call and self.call.state != "done":  # leave properly, and keep the notes
            self.call.leave()
            self.loop.run_until_complete(asyncio.wait(list(self.background), timeout=2.5))
        self.loop.run_until_complete(self.web.close())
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
        # The planner's spots refer to the screenshot it was given, so during a task
        # that one is not replaced until it looks again.
        if self.job is None or self.looking:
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
            self.leave_call()
            self.stop_all("Stopped")
        elif event == "takeover":
            self.stop_all("Stopped: you moved the mouse")

    def _talk(self) -> None:
        if self.call:
            self.call.hush()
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
        if self._about_chess(text):
            self.stop_all("", quiet=True)
            self.ui.chess(text)
            self._finish("")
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

    def _about_chess(self, text: str) -> bool:
        """For the board in this app. A bot on chess.com is a task like any other."""
        if playchess.named(text) or chesstalk.opening(text):
            return not chesstalk.online(text) and not playchess.refusal(text)
        return self.ui.chess_open is True and bool(chesstalk.spoken(text) or chesstalk.command(text))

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
        self.private = False
        self.job = Job(self.mode, self.keys.window, Halt(), direct, self.pointer, self.capture.bounds)
        self.job.known = set(win32.top_windows())
        if safety.playing(text):
            if self.game and _KEEP_ON.search(text) and win32.user32.IsWindow(self.game):
                self.job.hwnd, self.job.own = self.game, True  # wherever the user has put it meanwhile
        self.executor.loan = None
        self.capture.active = True
        self.executor.pointer.reset()
        self.executor.shown_at = None
        self.keys.guard_mouse = self.mode == "drive"
        self.ui.began(text)
        if self.speak:
            self.speaker.prepare()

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
        if playchess.named(text) or (self.game_chess and safety.playing(text) and _KEEP_ON.search(text) and not play2048.named(text)):
            return await self._chess(job, text)
        solo = job.mode != "dry-run" and safety.playing(text) and (
            play2048.named(text) or (self.game_2048 and job.hwnd == self.game and bool(_KEEP_ON.search(text))))
        below = 0  # play only once the board holds less than this, so after a new game was started
        if solo:
            ended, below = await self._solo_2048(job, text, below, first=True)
            if ended or self.job is not job:
                return
            self.ui.state(THINKING)
        self.took_over = False
        context = await self._context(job, first=True)
        self.send("task", task=task, text=text, mode=job.mode, context=context)
        broken = 0  # the turn in which a step failed
        answered = False  # the last step was the reply itself
        while self.job is job:
            m = await self.commands.get()
            if m["type"] == "done":
                if job.mode == "dry-run":
                    self._finish("Dry run: nothing was changed. Choose Own cursor in Settings to do it for real.")
                    return
                # A closing summary must not replace the answer on the screen and in the chat.
                summary = "" if answered else m["summary"] or ("Done" if not self.said else "")
                self._finish(summary, speak=not self.said)
                return
            if m["type"] == "observe":
                await self._settle(job)
                if solo:
                    ended, below = await self._solo_2048(job, text, below)
                    if ended or self.job is not job:
                        return
                self.ui.state(THINKING)
                context = await self._context(job)
                await self.executor.call(self.executor.between_steps)
                if self.took_over:  # the planner was let go, so it starts again from here
                    self.took_over, broken = False, 0
                    self.send("task", task=task, text=text, mode=job.mode, context=context)
                else:
                    self.send("context", task=task, context=context)
                continue
            if m["turn"] == broken:
                ok, note = False, "skipped: an earlier step failed"
            else:
                try:
                    command = parse_line(m["line"])
                    if command.verb == "document":
                        command = dataclasses.replace(command, doc=m.get("doc"))
                    ok, note = await self._execute(command, job, m.get("risk"))
                    answered = ok and command.verb == "say"
                    if self.job is job:
                        self._record(command, ok)
                except Rejected as e:
                    ok, note = False, str(e)
                if not ok:
                    broken = m["turn"]
            found, self.found = self.found, ""
            self.send("ack", task=task, turn=m["turn"], id=m["id"], ok=ok, msg=note, data=found if ok else "")

    async def _chess(self, job: Job, text: str) -> None:
        """Play a bot with the user's own engine. The AI is not asked for anything."""
        if no := playchess.refusal(text):
            self._finish(no, speak=True)
            return
        if job.mode == "dry-run":
            self._finish("Dry run: I would play chess against a bot on chess.com.")
            return
        game = None
        try:
            self.ui.message("Getting ready to play chess")
            if self.chess is None:
                from .chessengine import Engine

                self.chess = await asyncio.to_thread(Engine)
            self.chess.new_game()
            job.web = self.game_chess = True
            await self.web.start()
            self.web.show(front=False)
            game = playchess.Game(self.web, self.chess, lambda: self._unpaused(job), self.ui.message)
            await game.open(playchess.level(text), playchess.fresh(text))
            self._clock()
            self.ui.state(ACTING)
            result = await game.play()
        except Stopped:
            return
        except Exception as e:  # e.g. the window was closed
            log.info("chess failed: %s: %s", type(e).__name__, e)
            if self.job is job:
                self._finish(f"I had to stop playing chess: {e}", error=True, quiet=True)
            return
        if self.job is not job:
            return
        log.info("chess: %s after %d moves", result, game.made)
        self.ui.step("press", f"Played {game.made} moves of chess", True)
        self._finish(f"{result}, in {game.made} moves.")  # chess is a quiet game

    async def _solo_2048(self, job: Job, text: str, below: int, first: bool = False) -> tuple[bool, int]:
        """Play 2048 without the planner, if its board can be seen. Returns (the task
        has ended, below). The planner stays in charge of menus and new games."""
        call = self.executor.call
        eye = Eye(job.hwnd)

        def press(move: str) -> None:
            for left in (2, 1, 0):
                try:
                    return self.executor.move_key(Command("press", keys=(move,)), job)
                except RuntimeError:  # Windows sometimes refuses to bring a window forward
                    if not left or not win32.user32.IsWindow(job.hwnd):
                        raise
                    job.halt.sleep(0.5)

        player = Player(eye, press, job.halt.sleep)
        goal, limit = play2048.wishes(text)
        try:
            if first and self.ui.make_way(job.hwnd):
                await asyncio.sleep(0.08)
            board = await call(player.start, 0.0 if first else 2.0)
            if board is None and first and "2048" not in win32.title(job.hwnd):
                command = Command("open", text=play2048.URL)
                ok, _ = await self._execute(command, job, None)
                if self.job is not job:
                    return True, below
                self._record(command, ok)
                if not ok:
                    return False, below
                eye.hwnd = job.hwnd
                self.ui.message("Waiting for the game to load")
                board = await call(player.start, play2048.LOAD_S)
            if board is None:
                return False, below
            self.game, self.game_2048, self.game_chess = job.hwnd, True, False
            stuck = not solver2048.best_move(board)
            if first and (stuck or (play2048.fresh(text) and play2048.total(board) > 8)):
                return False, play2048.total(board)  # the planner starts a new game first
            if stuck or (below and play2048.total(board) >= below):
                return False, below
            if goal and max(board) >= goal:
                goal = 0
            if not goal and max(board) < 11:
                goal = 11
            self.send("cancel")  # a game can take many minutes: the planner must not wait for it
            self.took_over = True
            self._clock()
            self.ui.state(ACTING)
            alive = True
            while alive and not (goal and max(player.board) >= goal) and not (limit and player.moves >= limit):
                if player.moves % 10 == 0:
                    self.ui.message(f"Playing 2048. Best tile {1 << max(player.board)}, {player.moves} moves")
                await self._unpaused(job)
                alive = await call(player.step)
                if self.job is not job:
                    return True, below
        except Unplayable as e:
            log.info("2048: %s after %d moves", e, player.moves)
            return False, below
        except Stopped:
            return True, below
        except Exception as e:  # e.g. the window was closed
            log.info("2048 failed: %s: %s", type(e).__name__, e)
            if self.job is job:
                self.send("cancel")
                self._finish(f"I had to stop playing: {e}", error=True)
            return True, below
        finally:
            await call(eye.close)
        best = 1 << max(player.board)
        log.info("2048: best tile %d after %d moves", best, player.moves)
        self.ui.step("press", f"Played {player.moves} moves of 2048", True)
        if not alive:
            result = f"Game over. My best tile was {best}, after {player.moves} moves."
        elif goal and max(player.board) >= goal:
            result = f"I reached {best} in {player.moves} moves. Say keep playing to go on."
        else:
            result = f"I played {player.moves} moves. The best tile is {best}."
        self._finish(result, speak=True)
        return True, below

    def _record(self, cmd: Command, ok: bool) -> None:
        if cmd.acts or cmd.verb in ("say", "use"):
            self.ui.step(cmd.verb, describe(cmd, self.on), ok)

    async def _execute(self, cmd: Command, job: Job, risk: float | None) -> tuple[bool, str]:
        """Safety gate, confirmation, then the action itself."""
        if cmd.verb == "say":
            self._clock()
            self.said = True
            self.ui.message(cmd.text)
            self._reply(cmd.text)
            return True, ""
        if cmd.verb == "use":
            return await self._use(cmd, job)
        if cmd.verb == "wait":
            await asyncio.sleep(cmd.amount / 1000)
            return True, ""
        self.on = ""
        if cmd.verb == "browse" or (job.web and cmd.verb not in ("open", "document")):
            return await self._on_web(cmd, job, risk)
        job.web = False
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
            if cmd.verb in ("open", "document"):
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

    async def _on_web(self, cmd: Command, job: Job, risk: float | None) -> tuple[bool, str]:
        """A step in Takeoff's own browser. The same safety rules; the user's windows,
        keyboard and mouse are not involved."""
        try:
            await self._unpaused(job)
            if job.mode == "dry-run":
                self.ui.message(f"Dry run: {cmd.public()}")
                return True, f"dry run: {cmd.public()}"
            self.ui.state(ACTING)
            if cmd.verb == "browse":
                self.ui.message(describe(cmd).replace("Visited", "Visiting", 1))
                if cmd.text == "here":
                    if not self.web.running:
                        return False, "that page is not open any more"
                    note = ""
                else:
                    host = urlsplit(cmd.text).hostname or "another site"
                    # A page or an email could tell the model to carry what it read somewhere else.
                    if self.private and host not in NEEDS_ACCOUNT and not await self._confirm(
                            f"visit {host}, after reading private pages", job):
                        return False, "declined by the user"
                    await self.web.start()
                    if not is_search(cmd.text):
                        self.web.show(front=False)
                    note = await self.web.browse(cmd.text)
                job.web = True
            else:
                target = await self.web.inspect(cmd)
                self.on = target.name if cmd.verb != "press" else ""
                # Text put into a page never sends anything by itself, so its line breaks are harmless.
                judged = dataclasses.replace(cmd, text=" ".join(cmd.text.split())) if cmd.verb == "type" else cmd
                verdict = safety.assess(judged, target, self.task_text, risk)
                if verdict.action == safety.DENY:
                    self.ui.message(f"Blocked: {verdict.reason}", True)
                    return False, f"blocked: {verdict.reason}"
                if verdict.action == safety.CONFIRM:
                    draft = await self.web.draft()
                    reason = f"{verdict.reason}. The email goes {draft}" if draft else f"{verdict.reason} on {urlsplit(self.web.url).hostname}"
                    if not await self._confirm(reason, job):
                        return False, "declined by the user"
                    now = await self.web.inspect(cmd)
                    if (now.name, now.role, now.password) != (target.name, target.role, target.password) or await self.web.draft() != draft:
                        return False, "the page changed; look again"
                    self.ui.state(ACTING)
                self.ui.message(cmd.public())
                note = await self.web.perform(cmd)
            if urlsplit(self.web.url).hostname in NEEDS_ACCOUNT:
                self.private = True  # never read out in a call
            self._clock()
            log.info("did %s", "browse" if cmd.verb == "browse" else cmd.public())
            return True, note
        except WebError as e:
            log.info("failed %s: %s", "browse" if cmd.verb == "browse" else cmd.public(), e)
            return False, str(e)

    def _browser_closed(self) -> None:
        if self.job and self.job.web:
            self.stop_all("Stopped, because you closed Takeoff's browser")

    def show_browser(self) -> None:
        if not self.web.show():
            self.ui.message("Takeoff's browser is not open. It opens when a task needs a website.")

    def sign_in_browser(self) -> None:
        self.spawn(self._sign_in())

    async def _sign_in(self) -> None:
        if self.job and self.job.web:
            self.stop_all("Stopped")
        await self.web.close()  # one profile, one program at a time
        try:
            await asyncio.to_thread(self.web.sign_in)
            self.ui.message("Sign in, then close that window")
        except (WebError, OSError) as e:
            self.ui.message(str(e), True)

    async def _use(self, cmd: Command, job: Job) -> tuple[bool, str]:
        """Ask a connector. What would change something needs the user's OK."""
        self.found = ""
        try:
            await self._unpaused(job)
            question = self.connectors.question(cmd)
            if job.mode == "dry-run":
                self.ui.message(f"Dry run: {cmd.public()}{' (would ask first)' if question else ''}")
                return True, f"dry run: {cmd.public()}"
            if question and not await self._confirm(question, job):
                return False, "declined by the user"
            if self.job is not job:
                return False, "stopped"
            if cmd.text.startswith(PRIVATE):
                self.private = True
            self.ui.state(ACTING if question else THINKING)
            self.ui.message(describe(cmd).replace("Used", "Asking", 1))
            text = await self.connectors.run(cmd)
        except ConnectorError as e:
            log.info("failed use %s: %s", cmd.text, e)
            return False, str(e)
        self._clock()
        log.info("did use %s", cmd.text)
        if question:
            self.ui.connectors("", "")  # the page may show what changed
            return True, text
        self.found = text
        return True, "found; see the results"

    def _join_call(self, url: str) -> meeting.Call:
        last = ""

        def changed() -> None:
            nonlocal last
            self.ui.connectors("", "")
            if call.state != last and call.state in ("lobby", "done"):  # the user has to do or know something
                self._say(call.note if call.error or call.state == "lobby" else "I left the call.")
            last = call.state
            if self.job is None or call.state != "in":
                self.ui.message(call.note, call.error)

        voice = self.live_voice.name if self.live_voice else ""
        self.call = call = meeting.Call(self.cfg, url, voice, changed)
        self.spawn(call.run())
        return call

    def leave_call(self) -> None:
        if self.call:
            self.call.leave()

    def connect_to(self, key: str, secret: str) -> None:
        self.spawn(self._connect_to(key, secret))

    async def _connect_to(self, key: str, secret: str) -> None:
        error = token = ""
        self.connectors.busy = key
        self.ui.connectors("", "")
        try:
            await self.connectors.connect(key, secret)
        except NeedsToken:
            token = key
        except (ConnectorError, OSError) as e:
            error = f"Could not connect {self.connectors.all[key].name}: {e}."
        except (KeyError, ValueError, IndexError):
            error = f"Could not connect {self.connectors.all[key].name}: it sent an unexpected answer."
        finally:
            self.connectors.busy = ""
            self.ui.connectors(error, token)

    def disconnect_from(self, key: str) -> None:
        self.connectors.disconnect(key)
        self.ui.connectors("", "")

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
            allowed = await asyncio.wait_for(self.confirming, LONG_CONFIRM_S if job.web else CONFIRM_S)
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

    def _reply(self, text: str) -> None:
        """Answer the user: in the call, if Takeoff is in one."""
        if self.call and self.call.state == "in" and not self.private:
            self.spawn(self._reply_in_call(text))
        else:
            self._say(text)

    async def _reply_in_call(self, text: str) -> None:
        try:
            await self.call.speak(text)
        except meeting.CallError as e:
            log.info("answered here, not in the call: %s", e)
            self._say(text)

    def _say(self, text: str) -> None:
        if self.speak:
            self.speaker.say(text)

    async def _settle(self, job: Job) -> None:
        """Wait until the screen has reacted and stopped changing."""
        if job.web:
            try:
                await self.web.settle()
            except WebError:
                pass  # looking at it says what is wrong
            return
        self.capture.follow(job.hwnd)  # it may be on another monitor by now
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
        if job.web:
            try:
                seen, picture = await self.web.look()
            except WebError as e:
                seen, picture = {"window": f"Takeoff's browser: {e}", "process": "Takeoff's browser", "elements": []}, None
            if picture:
                self._put(protocol.FRAME + picture)
            return {**seen, "own": True, "connectors": self.connectors.guide()}
        if job.mode == "drive" and not first:
            job.hwnd = self.keys.window or job.hwnd
        elif job.mode == "background" and not first:
            self._follow(job)
        if safety.playing(self.task_text):
            self.game = job.hwnd
        self.capture.window = job.hwnd if job.mode == "background" else 0
        warm, self.warm = self.warm, None
        self.looking = True
        try:
            for _ in range(8):
                while win32.moving(job.hwnd) and not job.halt.stopped:
                    await asyncio.sleep(0.05)
                at = win32.rect(job.hwnd)
                self.capture.follow(job.hwnd)
                context = await self._look(job, warm if first and job.hwnd == self.keys.window else None)
                warm = None
                if win32.rect(job.hwnd) == at:  # else it was moved while being read
                    break
            job.bounds, job.seen = self.capture.bounds, (job.hwnd, at)
        finally:
            self.looking = False
        return {**context, "own": job.own, "connectors": self.connectors.guide(),
                "browser": self.web.title if self.web.running and self.web.url not in ("", "about:blank") else ""}

    @staticmethod
    def _follow(job: Job) -> None:
        """Go along with a dialog or window that the last steps opened, but never
        move to another window of the same program that the user has open."""
        windows = [h for h in win32.top_windows() if win32.title(h) and not win32.is_taskbar(h)]
        front = win32.foreground()
        if front != job.hwnd and win32.title(front) and win32.same_window(front, job.hwnd):
            job.hwnd, job.before = front, job.hwnd
        elif opened := [h for h in windows if h not in job.known and h != job.hwnd
                        and win32.pid(h) == win32.pid(job.hwnd)]:
            job.hwnd, job.before = opened[0], job.hwnd
        elif not win32.user32.IsWindow(job.hwnd) and win32.user32.IsWindow(job.before):
            job.hwnd = job.before
        job.known.update(windows)

    async def _look(self, job: Job, warm: asyncio.Task | None) -> dict:
        frame = asyncio.to_thread(self.capture.refresh)
        if warm and not warm.cancelled():
            # Read when the keys went down; the numbers still match self.ui.elements.
            _, context = await asyncio.gather(frame, warm)
            # Stale once the screen changed noticeably after the read began.
            if context["window"] == win32.title(job.hwnd) and self.capture.changed_at < self.warm_t + 0.5:
                return context
            return await self.executor.call(self.executor.snapshot, job.hwnd)
        _, context = await asyncio.gather(frame, self.executor.call(self.executor.snapshot, job.hwnd))
        return context

    # --- ending ------------------------------------------------------------------

    def _finish(self, text: str, error: bool = False, speak: bool = False, quiet: bool = False) -> None:
        self._clock()
        worker = self.worker
        if self.job:
            self.ui.ended(text, "failed" if error else "stopped" if text.startswith("Stopped") else "done")
        self._clear()
        if worker and worker is not asyncio.current_task(self.loop):
            worker.cancel()
        if text:
            self.ui.message(text, error)
            if (speak or error) and not quiet:
                self._say(text)
        self.ui.state(IDLE)

    def _clear(self) -> None:
        if self.job:
            self.job.halt.stop()
        self.job = self.worker = None
        self.task_id = ""
        self.keys.guard_mouse = False
        self.capture.active = False
        self.capture.window = 0
        self.executor.between_steps()
        self.answer(False)

    def stop_all(self, message: str, quiet: bool = False) -> None:
        """Emergency stop: no further input is sent after this returns, except to
        release a button or key that is already down."""
        if self.call:
            self.call.hush()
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

    def set_voice(self, name: str) -> None:
        self.speaker.cut()
        self.speaker.choose(name)
        self.speaker.say("Hi, I'm Takeoff. This is how I sound.")

    def set_speak(self, on: bool) -> None:
        self.speak = on
        if not on:
            self.speaker.cut()
