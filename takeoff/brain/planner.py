"""The planning loop: stream the model, send each command as its line completes."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import Awaitable, Callable

from ..config import Config
from ..grammar import Command, LineSplitter, Rejected, parse_line, quote
from ..safety import playing
from . import decide, prompt, writer
from .providers import Provider, ProviderError, with_retry

log = logging.getLogger("takeoff.planner")
ACK_TIMEOUT_S = 660.0  # includes the user answering a question, or being busy in another window
MAX_COMMANDS = 25  # per turn
MAX_FACTS = 12000  # characters of connector results kept for the model
PLAY_TURNS = 60  # a game needs many short looks; each one is a request
PLAY_FAILS = 4  # looks in a row in which no move worked, before giving up
PLAY_TURN_S = 4.5  # at least this long per look, to stay under free per-minute limits

Send = Callable[..., Awaitable[None]]


class TaskFailed(RuntimeError):
    pass


class Planner:
    """One task. The session feeds `on_ack` and `on_context` from the socket."""

    def __init__(self, cfg: Config, provider: Provider, send: Send, frame: Callable[[], bytes | None],
                 task_id: str, text: str, mode: str, past: list[tuple[str, str]],
                 last: writer.Document | None = None):
        self.cfg, self.provider, self.send, self.frame = cfg, provider, send, frame
        self.id, self.text, self.mode, self.past = task_id, text, mode, past
        self.last = last  # the last document written, to change it on request
        self.steps: list[str] = []
        self.facts: list[tuple[str, str]] = []  # what connectors found: (command, result)
        self.lookups = 0
        self.notes: list[str] = []  # what the model wants to remember
        self._acks: dict[tuple[int, int], asyncio.Future] = {}
        self._asked: dict[tuple[int, int], str] = {}
        self._context: asyncio.Queue[dict] = asyncio.Queue()

    def on_ack(self, turn: int, n: int, ok: bool, msg: str, data: str = "") -> None:
        future = self._acks.get((turn, n))
        if future and not future.done():
            if data and ok:
                self.lookups += 1
                self.facts.append((self._asked.get((turn, n), ""), data[:MAX_FACTS]))
                while sum(len(d) for _, d in self.facts) > MAX_FACTS:
                    self.facts.pop(0)
            future.set_result((ok, msg))

    def on_context(self, context: dict) -> None:
        self._context.put_nowait(context)

    async def run(self, context: dict) -> str:
        asked = failed = False
        note, silent, stuck = "", 0, 0
        seen: dict[tuple, int] = {}  # the same steps on the same screen
        play = playing(self.text)
        turns = 1 if self.mode == "dry-run" else max(self.cfg.max_turns, PLAY_TURNS) if play else self.cfg.max_turns
        for turn in range(1, turns + 1):
            started = time.monotonic()
            jpeg = self.frame()
            image = jpeg if jpeg and decide.needs_image(self.cfg, self.text, context, turn, asked, failed) else None
            user = prompt.build(self.text, self.mode, context, self.steps, self.past, image is not None, note, play, self.facts, self.notes)
            known, noted = self.lookups, len(self.notes)
            sent, finished, asked = await self._turn(turn, user, image)
            results = await self._results(turn, sent)
            failed = any(not ok for _, ok, _ in results)
            names = {e["n"]: f'{e["role"]} "{e.get("name", "")[:60]}"' for e in context.get("elements", [])}
            for cmd, ok, msg in results:
                # Numbers change every turn, so record what the control was.
                on = f" ({names[cmd.element]})" if cmd.element in names else ""
                what = f'browse "{cmd.text[:300]}"' if cmd.verb == "browse" else cmd.public()
                self.steps.append(f"{what}{on} -> {'ok' if ok else 'FAILED'}{': ' + msg if msg else ''}")
            # It has not read what it just looked up yet, so it cannot be finished.
            if finished is not None and not failed and (
                    self.lookups == known or sent[-1].verb == "document"):
                return finished
            if any(msg == "declined by the user" for _, _, msg in results):
                return "Stopped: you declined a step."
            stuck = stuck + 1 if results and not any(ok for cmd, ok, _ in results if cmd.acts) else 0
            if play and stuck == PLAY_FAILS:
                why = next((msg for _, ok, msg in results if not ok and msg), "no move worked")
                raise TaskFailed(f"I can't reach the game: {why}. Click on the game, then ask again.")
            silent = silent + 1 if not sent and not asked and len(self.notes) == noted else 0
            if silent == 2:
                raise TaskFailed("the model did not give usable commands")
            note = "Your last reply had no valid command. Use the command format exactly." if silent else ""
            if sent and not play:
                same = (tuple((c.public(), c.text) for c in sent), repr(context.get("elements"))[:20000], context.get("text", ""))
                seen[same] = seen.get(same, 0) + 1
                if seen[same] == 4:
                    raise TaskFailed("I got stuck: the same step keeps changing nothing." + self._so_far())
                if seen[same] > 1:
                    note = prompt.LOOP_NOTE
            if turn < turns:
                await self.send("observe", task=self.id, turn=turn, frame=True)
                async with asyncio.timeout(ACK_TIMEOUT_S):  # the user may have paused it
                    context = await self._context.get()
                if play:
                    await asyncio.sleep(max(0.0, started + PLAY_TURN_S - time.monotonic()))
                    if not note and sent and jpeg is not None and self.frame() == jpeg:
                        note = prompt.STUCK_NOTE
        if self.mode == "dry-run":
            return "Dry run finished."
        if play:
            return "Taking a break from the game. Say keep playing to go on."
        raise TaskFailed(f"I stopped after {turns} rounds without finishing." + self._so_far())

    def _so_far(self) -> str:
        return " What I found: " + "; ".join(self.notes[-6:])[:500] if self.notes else ""

    async def _turn(self, turn: int, user: str, image: bytes | None):
        """Stream one reply. Returns (commands sent, done summary or None, look asked)."""
        async def status(text: str) -> None:
            await self.send("status", task=self.id, text=text)

        splitter, sent = LineSplitter(), []
        t0 = time.perf_counter()
        stream = with_retry(self.provider, status, lambda: self.provider.stream(prompt.SYSTEM, user, image),
                            image is not None)
        finished, looked, wanted = None, False, None
        early: list[str] = []  # what it wanted to say about a lookup it had not read yet

        async def handle(line: str) -> bool:
            """Act on one line; True ends the turn."""
            nonlocal finished, looked, wanted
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
            if cmd.verb == "note":
                self.notes.append(cmd.text[:600])
                return False
            if wanted is not None:
                return False  # it was written for a screen that the document will replace
            if cmd.verb == "document":
                wanted = cmd  # written once this reply is complete
                return False
            if cmd.verb == "say" and any(c.verb == "use" for c in sent):
                early.append(line)
                return False
            await pass_on(cmd, line)
            return len(sent) >= MAX_COMMANDS

        async def pass_on(cmd: Command, line: str) -> None:
            n = len(sent)
            self._acks[(turn, n)] = asyncio.get_running_loop().create_future()
            sent.append(cmd)
            self._asked[(turn, n)] = cmd.public()
            score = await decide.risk(self.cfg, self.provider, self.text, cmd)
            await self.send("cmd", task=self.id, turn=turn, id=n, line=line, risk=score)
            log.info("turn %d +%d ms: %s", turn, (time.perf_counter() - t0) * 1000, cmd.public())

        async def read() -> None:
            async for piece in stream:
                for line in splitter.feed(piece):
                    if await handle(line):
                        return
            for line in splitter.close():
                await handle(line)

        try:
            await read()
        except ProviderError as e:
            if not sent:
                raise
            log.warning("the stream broke after %d commands: %s", len(sent), e)
        finally:
            await stream.aclose()
        if early:
            known = self.lookups
            acks = [await asyncio.wait_for(asyncio.shield(self._acks[(turn, n)]), ACK_TIMEOUT_S) for n in range(len(sent))]
            # Fine after a change that was made; a guess if there are results to read, or it failed.
            if self.lookups == known and all(ok for ok, _ in acks):
                for line in early:
                    await pass_on(parse_line(line), line)
            else:
                log.info("turn %d: dropped an answer given before its lookup", turn)
        if wanted is not None:
            for n in range(len(sent)):  # what was just looked up goes into the document
                await asyncio.wait_for(asyncio.shield(self._acks[(turn, n)]), ACK_TIMEOUT_S)
            sent.append(await self._document(turn, len(sent), wanted, status))
        return sent, finished, looked

    async def _document(self, turn: int, n: int, cmd: Command, status) -> Command:
        if self.mode == "dry-run":
            title, doc = cmd.text, None
        else:
            self.last = await writer.write(self.cfg, self.provider, status, cmd.text, self.text, self.last,
                                           self.facts)
            title, doc = self.last.title, self.last.wire()
        self._acks[(turn, n)] = asyncio.get_running_loop().create_future()
        await self.send("cmd", task=self.id, turn=turn, id=n, line="document " + quote(title), risk=None, doc=doc)
        return replace(cmd, text=title)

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
