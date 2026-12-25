"""Plays 2048 on the screen without asking the AI for moves: read the board,
work out the best move, press the key, check what happened."""

from __future__ import annotations

import re
import time
from typing import Callable

import mss
import numpy as np

from . import board2048, solver2048, win32
from .solver2048 import Board

URL = "https://play2048.co/"
SETTLE_S = 0.08  # a board that looks the same for this long is not moving
REACT_S = 1.2  # a move that changed nothing by then was not taken
READ_S = 2.5
LOAD_S = 30.0  # the page shows an empty board for a while when the PC is busy
HIDDEN_S = 8.0  # how long something may cover the board in the middle of a game
MISSES = 3
LOST = 12

_NAME = re.compile(r"\b2[ ,.]?048\b|\b20[ -]48\b|\btwenty[ -]forty[ -]eight\b", re.I)
_FRESH = re.compile(r"\b(new game|start over|restart|another|from (?:the )?(?:start|beginning|scratch))\b", re.I)
_GOAL = re.compile(r"\b(?:until|till|reach|get|make|hit)\b\D{0,30}?(\d[\d,]*)\b(?!\s*(?:moves?|times|minutes?))", re.I)
_LIMIT = re.compile(r"\b(\d+) moves?\b", re.I)


class Unplayable(RuntimeError):
    """The board cannot be read or does not react."""


def named(text: str) -> bool:
    return bool(_NAME.search(text))


def fresh(text: str) -> bool:
    return bool(_FRESH.search(text))


def wishes(text: str) -> tuple[int, int]:
    """(tile to reach as a power of two or 0, number of moves or 0)."""
    goal = limit = 0
    if m := _GOAL.search(text):
        n = int(m[1].replace(",", ""))
        if 8 <= n <= 65536 and n & (n - 1) == 0:
            goal = n.bit_length() - 1
    if m := _LIMIT.search(text):
        limit = int(m[1])
    return goal, limit


def total(board: Board) -> int:
    return sum(1 << t for t in board if t)


class Eye:
    """Looks at the board in one window. Use it from one thread."""

    def __init__(self, hwnd: int):
        self.hwnd = hwnd
        self._size: tuple[int, int] | None = None
        self._grid: board2048.Grid | None = None
        self._lost = 0  # looks in a row that showed no board where it was
        self._screen = None

    def _window(self, box: tuple[int, int, int, int]) -> np.ndarray | None:
        """This part of the window, given in pixels from its corner."""
        left, top, right, bottom = win32.rect(self.hwnd)
        if win32.covered(self.hwnd):
            if (shot := win32.picture(self.hwnd)) is None:
                return None
            image = np.frombuffer(shot[2], np.uint8).reshape(shot[1], shot[0], 4)[box[1]:box[3], box[0]:box[2]]
        else:
            if self._screen is None:
                self._screen = mss.mss()
            shot = self._screen.grab({"left": left + box[0], "top": top + box[1],
                                      "width": box[2] - box[0], "height": box[3] - box[1]})
            image = np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)
        return image[..., 2::-1]

    def board(self) -> Board | None:
        left, top, right, bottom = win32.rect(self.hwnd)
        size = (right - left, bottom - top)
        if min(size) < 200 or win32.user32.IsIconic(self.hwnd):
            return None
        if size != self._size:
            self._size, self._grid = size, None
        if self._grid is None:
            if (image := self._window((0, 0, *size))) is None or (grid := board2048.find(image)) is None:
                return None
            tiles = board2048.read(image, grid)
            if tiles and any(tiles):
                self._grid = grid
        else:
            g, half = self._grid, round(self._grid.size / 2)
            x, y = max(0, int(g.x) - half), max(0, int(g.y) - half)
            image = self._window((x, y, min(size[0], x + 2 * half), min(size[1], y + 2 * half)))
            tiles = image is not None and board2048.read(image, board2048.Grid(g.x - x, g.y - y, g.size))
            self._lost = 0 if tiles else self._lost + 1
            if self._lost >= LOST:  # it moved or changed its size, not only its tiles
                self.forget()
        return tiles if tiles and any(tiles) else None  # a page that is still loading shows no tiles

    def forget(self) -> None:
        """Look for the board again: the page may have scrolled."""
        self._grid, self._lost = None, 0

    def close(self) -> None:
        if self._screen is not None:
            self._screen.close()
            self._screen = None


class Player:
    def __init__(self, eye: Eye, press: Callable[[str], None], sleep: Callable[[float], None] = time.sleep):
        self.eye, self.press, self.sleep = eye, press, sleep
        self.board: Board | None = None
        self.moves = self.misses = 0

    def start(self, wait: float = 0.0) -> Board | None:
        """Find the board, waiting up to this long for the page."""
        end = time.monotonic() + wait
        while (board := self._still(0.6)) is None and time.monotonic() < end:
            self.sleep(0.1)
        self.board = board
        return board

    def _still(self, limit: float) -> Board | None:
        """The board once it has stopped moving."""
        last, since, end = None, 0.0, time.monotonic() + limit
        while (now := time.monotonic()) < end:
            board = self.eye.board()
            if board is None or board != last:
                last, since = board, now
            elif now - since >= SETTLE_S:
                return board
            self.sleep(0.015)
        return None

    def step(self) -> bool:
        """Make one move. False when no move is left. Raises Unplayable."""
        before = self.board
        move = solver2048.best_move(before)
        if not move:
            return False
        self.press(move)
        pressed, last, since = time.monotonic(), None, 0.0
        while (now := time.monotonic()) - pressed < READ_S:
            board = self.eye.board()
            if board is not None and board != before:
                # Exactly what this move leads to; or something else that stays, when the user played too.
                if solver2048.follows(before, move, board) or (board == last and now - since >= 2 * SETTLE_S):
                    self.board, self.misses = board, 0
                    self.moves += 1
                    return True
            if board != last:
                last, since = board, now
            if board == before and now - pressed > REACT_S:
                break
            self.sleep(0.015)
        self.misses += 1
        if self.misses == MISSES:
            raise Unplayable("the game does not react")
        self.eye.forget()
        if (board := self._still(HIDDEN_S)) is None:
            raise Unplayable("the board is covered or cannot be read")
        self.board = board
        return True
