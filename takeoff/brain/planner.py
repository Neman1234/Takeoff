"""The planning loop: stream the model, send each command as its line completes."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from ..config import Config
from ..grammar import LineSplitter, Rejected, parse_line
from ..safety import playing
from . import decide, prompt
from .providers import Provider, ProviderError, with_retry

log = logging.getLogger("takeoff.planner")
ACK_TIMEOUT_S = 120.0  # includes the user answering a confirmation
MAX_COMMANDS = 25  # per turn
PLAY_TURNS = 60  # a game needs many short looks; each one is a request
PLAY_FAILS = 4  # looks in a row in which no move worked, before giving up
PLAY_TURN_S = 4.5  # at least this long per look, to stay under free per-minute limits

Send = Callable[..., Awaitable[None]]


class TaskFailed(RuntimeError):
    pass


class Planner:
    """One task. The session feeds `on_ack` and `on_context` from the socket."""

    def __init__(self, cfg: Config, provider: Provider, send: Send, frame: Callable[[], bytes | None],
                 task_id: str, text: str, mode: str, past: list[tuple[str, str]]):
        self.cfg, self.provider, self.send, self.frame = cfg, provider, send, frame
        self.id, self.text, self.mode, self.past = task_id, text, mode, past
        self.steps: list[str] = []
        self._acks: dict[tuple[int, int], asyncio.Future] = {}
        self._context: asyncio.Queue[dict] = asyncio.Queue()

    def on_ack(self, turn: int, n: int, ok: bool, msg: str) -> None:
        future = self._acks.get((turn, n))
        if future and not future.done():
            future.set_result((ok, msg))

    def on_context(self, context: dict) -> None:
        self._context.put_nowait(context)

    async def run(self, context: dict) -> str:
        asked = failed = False
        note, silent, stuck = "", 0, 0
        play = playing(self.text)
        turns = 1 if self.mode == "dry-run" else max(self.cfg.max_turns, PLAY_TURNS) if play else self.cfg.max_turns
        for turn in range(1, turns + 1):
            started = time.monotonic()
            jpeg = self.frame()
            image = jpeg if jpeg and decide.needs_image(self.cfg, self.text, context, turn, asked, failed) else None
            user = prompt.build(self.text, self.mode, context, self.steps, self.past, image is not None, note, play)
            sent, finished, asked = await self._turn(turn, user, image)
            results = await self._results(turn, sent)
            failed = any(not ok for _, ok, _ in results)
            names = {e["n"]: f'{e["role"]} "{e.get("name", "")[:60]}"' for e in context.get("elements", [])}
            for cmd, ok, msg in results:
                # Numbers change every turn, so record what the control was.
                on = f" ({names[cmd.element]})" if cmd.element in names else ""
                self.steps.append(f"{cmd.public()}{on} -> {'ok' if ok else 'FAILED'}{': ' + msg if msg else ''}")
            if finished is not None and not failed:
                return finished
            if any(msg == "declined by the user" for _, _, msg in results):
                return "Stopped: you declined a step."
            stuck = stuck + 1 if results and not any(ok for cmd, ok, _ in results if cmd.acts) else 0
            if play and stuck == PLAY_FAILS:
                why = next((msg for _, ok, msg in results if not ok and msg), "no move worked")
                raise TaskFailed(f"I can't reach the game: {why}. Click on the game, then ask again.")
            silent = silent + 1 if not sent and not asked else 0
            if silent == 2:
                raise TaskFailed("the model did not give usable commands")
            note = "Your last reply had no valid command. Use the command format exactly." if silent else ""
            if turn < turns:
                await self.send("observe", task=self.id, turn=turn, frame=True)
                async with asyncio.timeout(20):
                    context = await self._context.get()
                if play:
                    await asyncio.sleep(max(0.0, started + PLAY_TURN_S - time.monotonic()))
                    if not note and sent and jpeg is not None and self.frame() == jpeg:
                        note = prompt.STUCK_NOTE
        if self.mode == "dry-run":
            return "Dry run finished."
        if play:
            return "Taking a break from the game. Say keep playing to go on."
        raise TaskFailed(f"not finished after {turns} turns")

    async def _turn(self, turn: int, user: str, image: bytes | None):
        """Stream one reply. Returns (commands sent, done summary or None, look asked)."""
        async def status(text: str) -> None:
            await self.send("status", task=self.id, text=text)

        splitter, sent = LineSplitter(), []
        t0 = time.perf_counter()
        stream = with_retry(self.provider, status, lambda: self.provider.stream(prompt.SYSTEM, user, image),
                            image is not None)
        finished, looked = None, False

        async def handle(line: str) -> bool:
            """Act on one line; True ends the turn."""
            nonlocal finished, looked
            try:
                cmd = parse_line(line)
            except Rejected as e:
                log.info("ignored a planner line (%s)", e)
                return False
            if cmd.verb == "done":
                finished = cmd.text
                return True
            if cmd.verb == "look":
                looked = True
                return True
            n = len(sent)
            self._acks[(turn, n)] = asyncio.get_running_loop().create_future()
            sent.append(cmd)
            score = await decide.risk(self.cfg, self.provider, self.text, cmd)
            await self.send("cmd", task=self.id, turn=turn, id=n, line=line, risk=score)
            log.info("turn %d +%d ms: %s", turn, (time.perf_counter() - t0) * 1000, cmd.public())
            return len(sent) >= MAX_COMMANDS

        try:
            async for piece in stream:
                for line in splitter.feed(piece):
                    if await handle(line):
                        return sent, finished, looked
            for line in splitter.close():
                await handle(line)
        except ProviderError as e:
            if not sent:
                raise
            log.warning("the stream broke after %d commands: %s", len(sent), e)
        finally:
            await stream.aclose()
        return sent, finished, looked

    async def _results(self, turn: int, sent: list) -> list:
        out = []
        for n, cmd in enumerate(sent):
            try:
                ok, msg = await asyncio.wait_for(self._acks[(turn, n)], ACK_TIMEOUT_S)
            except TimeoutError:
                raise TaskFailed(f"no result for: {cmd.public()}") from None
            out.append((cmd, bool(ok), str(msg)[:160]))
        self._acks.clear()
        return out
