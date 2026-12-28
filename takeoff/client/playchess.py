"""Plays chess against the bots on chess.com, in Takeoff's own browser, with the user's
engine Gambit. Only on the page for bots: an engine against people is cheating."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Awaitable, Callable

from .chessrules import START, Position, number, seen
from .web import Web, WebError

URL = "https://www.chess.com/play/computer"
THINK_S = 2.0
REPLY_S = 180.0  # how long a bot may think
TAKEN_S = 4.0  # a move the page has not shown by then was not taken
LEVELS = ("Beginner", "Intermediate", "Advanced", "Master")
_LEVEL = ((3, r"master|grandmaster|hardest|strongest|toughest|best bot|impossible"), (2, r"advanced|hard|strong|tough|difficult"),
          (1, r"intermediate|medium|normal|average"), (0, r"beginner|easy|easiest|weak"))
_PEOPLE = re.compile(r"\b(people|persons?|humans?|friends?|strangers?|someone|somebody|real players?|other players?|rated|ranked|tournament|"
                     r"lichess|my (?:brother|sister|dad|mom|teacher|classmate|partner)s?)\b", re.I)
_ME = re.compile(r"\b(?:with|against|versus|vs\.?|beat) me\b", re.I)
_ASKING = re.compile(r"^\W*(?:how|what|who|when|where|why|is|are|did|does|teach|explain|tell)\b", re.I)
_FRESH = re.compile(r"\b(new game|start over|restart|another|again|rematch)\b", re.I)


class Unplayable(RuntimeError):
    """In words that fit a reply to the user."""


def named(text: str) -> bool:
    """A request to play chess, not one about it."""
    return bool(re.search(r"\bchess\b", text, re.I) and re.search(r"\b(?:play(?:ing)?|beat|win|challenge)\b", text, re.I)
                and not _ASKING.search(text) and not re.search(r"\b(?:videos?|music|songs?|youtube|movies?)\b", text, re.I))


def refusal(text: str) -> str:
    if _PEOPLE.search(text):
        return ("I only play chess against computer bots. Using an engine against real people is cheating, and it can get your "
                "account banned. Say play chess, and I will take on a bot.")
    if _ME.search(text):
        return "I can't play against you yet, only against computer bots. For a game against your engine, open your Gambit chess trainer page."
    return ""


def level(text: str) -> int:
    return next((n for n, words in _LEVEL if re.search(rf"\b(?:{words})\b", text, re.I)), 2)


def fresh(text: str) -> bool:
    return bool(_FRESH.search(text))


LOOK = r"""(() => { const b = document.querySelector('wc-chess-board'), out = {path: location.hostname + location.pathname};
  if (!b) return out;
  const cells = Array(64).fill('.'), at = e => { const m = /square-(\d)(\d)/.exec(e.className); return m ? (m[2] - 1) * 8 + (m[1] - 1) : -1; };
  for (const e of b.querySelectorAll('.piece')) { const m = /\b([wb])([pnbrqk])\b/.exec(e.className), s = at(e);
    if (m && s >= 0) cells[s] = m[1] === 'w' ? m[2].toUpperCase() : m[2]; }
  out.board = cells.join(''); out.flipped = b.classList.contains('flipped');
  out.marks = [...b.querySelectorAll('.highlight')].map(at).filter(s => s >= 0);
  out.promoting = !!b.querySelector('.promotion-window,.promotion-piece');
  out.playing = [...document.querySelectorAll('button')].some(e => /^resign$/i.test((e.getAttribute('aria-label') || e.innerText || '').trim()));
  const o = document.querySelector('[class*="game-over-modal"],[class*="game-over-message"]');
  out.over = o ? (o.innerText || 'over').replace(/\s+/g, ' ').trim().slice(0, 120) || 'over' : '';
  const n = document.querySelector('[data-bot-selection-name] .cc-selected-border'); out.bot = n ? n.closest('[data-bot-selection-name]').dataset.botSelectionName : '';
  return out; })()"""

SQUARE = r"""((s, flipped) => { const b = document.querySelector('wc-chess-board'); let r = b.getBoundingClientRect();
  if (r.top < 0 || r.bottom > innerHeight) { b.scrollIntoView({block: 'center', behavior: 'instant'}); r = b.getBoundingClientRect(); }
  let x = s % 8, y = 7 - (s >> 3); if (flipped) { x = 7 - x; y = 7 - y; }
  const px = r.left + (x + .5) * r.width / 8, py = r.top + (y + .5) * r.height / 8, top = document.elementFromPoint(px, py);
  return {x: px, y: py, free: !!top && (b.contains(top) || top === b)}; })"""

BUTTON = r"""(names => { for (const n of names) for (const e of document.querySelectorAll('button,[role=button]')) {
  const r = e.getBoundingClientRect(), t = (e.getAttribute('aria-label') || e.innerText || '').trim().toLowerCase();
  if (t !== n || !r.width || e.disabled) continue; const x = r.left + r.width / 2, y = r.top + r.height / 2, top = document.elementFromPoint(x, y);
  if (top && (e.contains(top) || top.contains(e))) return {x, y, name: n}; } return null; })"""

GROUP = r"""(name => { const t = [...document.querySelectorAll('.bot-group-accordion-sectionTitle')].find(e => e.textContent.trim() === name);
  if (!t) return null; const g = t.closest('[data-group-uuid]'), open = !!g.querySelector('[data-bot-selection-name]');
  t.scrollIntoView({block: 'center', behavior: 'instant'}); const r = t.getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2, open}; })"""

BOT = r"""(name => { const t = [...document.querySelectorAll('.bot-group-accordion-sectionTitle')].find(e => e.textContent.trim() === name);
  const all = t ? [...t.closest('[data-group-uuid]').querySelectorAll('[data-bot-selection-name]')].filter(e => e.querySelector('.bot-enabled') && !e.querySelector('[class*=lock]')) : [];
  const e = all[all.length - 1]; if (!e) return null; e.scrollIntoView({block: 'center', behavior: 'instant'}); const r = e.getBoundingClientRect();
  return {x: r.left + r.width / 2, y: r.top + Math.min(r.height, 60) / 2, name: e.dataset.botSelectionName}; })"""

PROMOTE = r"""(k => { const e = document.querySelector(`.promotion-piece.${k}`); if (!e) return null; const r = e.getBoundingClientRect();
  return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })"""


class Game:
    def __init__(self, web: Web, engine, ready: Callable[[], Awaitable[None]], say: Callable[[str], None]):
        self.web, self.engine, self.ready, self.say = web, engine, ready, say
        self.bot = "the bot"
        self.white = True  # the colour we play
        self.start, self.moves, self.pos = START, [], Position.from_fen(START)
        self.made = 0

    async def _ask(self, function: str, *args):
        return await self.web._js(f"{function}({', '.join(json.dumps(a) for a in args)})", fresh=not self.web._world)

    async def look(self) -> dict:
        for tries in range(5):
            try:
                now = await self.web._js(LOOK, fresh=not self.web._world)
                break
            except WebError:
                if tries == 4 or not self.web.running:
                    raise
                await asyncio.sleep(0.4)
        if not re.fullmatch(r"(www\.)?chess\.com/play/computer(/.*)?", now["path"]):
            raise Unplayable("this is no longer the page for games against bots")
        return now

    async def _press(self, *names: str) -> bool:
        spot = await self._ask(BUTTON, [n.lower() for n in names])
        if spot:
            await self.web._click(spot["x"], spot["y"])
            await asyncio.sleep(0.6)
        return bool(spot)

    # --- starting ---------------------------------------------------------------

    async def open(self, rank: int, new: bool) -> None:
        """Sit down at a game that is under way, or start one."""
        if self.web.running and self.web.url.startswith(URL) and not new:
            now = await self.look()
            if now.get("playing") and not now["over"]:
                self._join(now)
                return
        await self.web.browse(URL)
        end = time.monotonic() + 40
        while not (await self.look()).get("board"):
            if time.monotonic() > end:
                raise Unplayable("the chess page did not load")
            await asyncio.sleep(0.5)
        await asyncio.sleep(1.0)
        await self._press("start")  # its welcome
        if not (await self.look())["playing"]:
            await self._choose(rank)
        end = time.monotonic() + 30
        while not (now := await self.look()).get("playing"):
            if time.monotonic() > end:
                raise Unplayable("the game did not start. The site may have changed, or want you to do something first")
            await self.ready()
            await self._press("got it!", "got it", "play", "start")
            await asyncio.sleep(0.8)
        self._join(now)

    async def _choose(self, rank: int) -> None:
        for name in reversed(LEVELS[:rank + 1]):  # some are only for members: take the next lower
            group = await self._ask(GROUP, name)
            if not group:
                continue
            if not group["open"]:
                await self.web._click(group["x"], group["y"])
                await asyncio.sleep(0.8)
            if bot := await self._ask(BOT, name):
                await self.web._click(bot["x"], bot["y"])
                await asyncio.sleep(0.8)
                self.bot = bot["name"]
                return

    def _join(self, now: dict) -> None:
        self.white = not now["flipped"]
        if now["board"] == Position.from_fen(START).board:
            self.start, self.moves, self.pos = START, [], Position.from_fen(START)
            return
        if now["board"].count("K") != 1 or now["board"].count("k") != 1:
            raise Unplayable("I cannot read this board")
        # The side that moved last is the one on a marked square.
        moved = next((now["board"][s] for s in now["marks"] if now["board"][s] != "."), "")
        self.pos = seen(now["board"], moved.islower() if moved else self.white)
        self.start, self.moves = self.pos.fen(), []

    def follow(self, now: dict) -> bool:
        """Take in what is on the board. False while it makes no sense, as in an animation."""
        if now["board"] == self.pos.board:
            return True
        if move := self.pos.led_to(now["board"]):
            self._play(move)
            return True
        return False

    def _play(self, move: str) -> None:
        self.pos = self.pos.play(move)
        self.moves.append(move)

    # --- playing ----------------------------------------------------------------

    def ended(self) -> str:
        if self.pos.moves():
            return ""
        if not self.pos.check():
            return "It is a draw by stalemate"
        return f"I beat {self.bot} by checkmate" if self.pos.white != self.white else f"{self.bot} beat me by checkmate"

    async def _spot(self, square: int) -> dict:
        end = time.monotonic() + 20
        while True:
            spot = await self._ask(SQUARE, square, not self.white)
            if spot["free"]:
                return spot
            if time.monotonic() > end:
                raise Unplayable("something on the page covers the board")
            await self._press("got it!", "got it", "close", "no thanks", "not now")
            await asyncio.sleep(0.4)

    async def _make(self, move: str) -> None:
        after = self.pos.play(move).board
        for _ in range(3):
            for square in (move[:2], move[2:4]):
                spot = await self._spot(number(square))
                await self.web._click(spot["x"], spot["y"])
                await asyncio.sleep(0.12)
            end, picked = time.monotonic() + TAKEN_S, False
            while time.monotonic() < end:
                if len(move) == 5 and not picked and (spot := await self._ask(PROMOTE, ("w" if self.white else "b") + move[4])):
                    await self.web._click(spot["x"], spot["y"])
                    picked = True
                now = await self.look()
                # The bot may have answered already.
                if now["board"] == after or self.pos.play(move).led_to(now["board"]):
                    self._play(move)
                    self.made += 1
                    return
                await asyncio.sleep(0.08)
        raise Unplayable("the board does not take my move")

    async def play(self) -> str:
        """Until the game is over. Returns how it ended."""
        waiting = lost = time.monotonic()
        while True:
            await self.ready()
            now = await self.look()
            known = bool(now.get("board")) and self.follow(now)
            if known:
                lost = time.monotonic()
                if end := self.ended():
                    return end
            if now.get("over"):
                return f"The game against {self.bot} is over: {now['over']}"
            if not known:
                if time.monotonic() - lost > 6:  # e.g. the user took a move back
                    self._join(now)
                await asyncio.sleep(0.15)
                continue
            if self.pos.white != self.white:
                if time.monotonic() - waiting > REPLY_S:
                    raise Unplayable(f"{self.bot} does not move")
                await asyncio.sleep(0.15)
                continue
            self.say(f"Playing chess against {self.bot}. Move {self.pos.turn}, thinking")
            move = self.engine.book(self.moves) if self.start == START else ""
            if not move:
                move = (await asyncio.to_thread(self.engine.best, self.start, self.moves, THINK_S)).move
            if move not in self.pos.moves():
                raise Unplayable("my engine and the board disagree")
            await self.ready()
            await self._make(move)
            waiting = time.monotonic()
