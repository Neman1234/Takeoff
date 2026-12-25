"""Picks moves for 2048 by looking ahead over every place a new tile can appear
(expectimax). Boards are handled thousands at a time with numpy.

A board is 16 numbers, row by row: 0 for empty, else the power of two (2048 is 11).
Inside, a row is packed into 16 bits, 4 per tile, so whole rows are table lookups.
"""

from __future__ import annotations

import functools

import numpy as np

MOVES = ("left", "right", "up", "down")
MAX_BOARDS = 10_000  # look one move deeper while the next step stays below about this
LOST = -1e6

Board = tuple[int, ...]


def slide(line: tuple[int, ...]) -> tuple[int, ...]:
    """One row pushed to the left."""
    tiles, out = [t for t in line if t], []
    while tiles:
        if len(tiles) > 1 and tiles[0] == tiles[1]:
            out.append(min(tiles[0] + 1, 15))
            del tiles[:2]
        else:
            out.append(tiles.pop(0))
    return tuple(out + [0] * (4 - len(out)))


def _worth(tiles: np.ndarray) -> np.ndarray:
    """How good each row is: room, possible merges, and tiles in order of size.
    The weights are those of nneonneo's 2048-ai, which were tuned by search."""
    t = tiles.astype(np.float64)
    empty = (tiles == 0).sum(1)
    merges = np.zeros(len(tiles))
    for a, b in ((0, 1), (1, 2), (2, 3), (0, 2), (1, 3)):
        between = (tiles[:, a + 1:b] == 0).all(1)
        merges += (tiles[:, a] == tiles[:, b]) & (tiles[:, a] > 0) & between
    fourth = t ** 4
    step = fourth[:, :-1] - fourth[:, 1:]
    disorder = np.minimum(np.maximum(step, 0).sum(1), np.maximum(-step, 0).sum(1))
    return 200_000 + 270 * empty + 700 * merges - 47 * disorder - 11 * (t ** 3.5).sum(1)


@functools.cache
def _tables() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For every row there is: the row after left, after right, and its worth."""
    every = np.arange(65536, dtype=np.uint32)
    tiles = np.stack([(every >> s) & 15 for s in (12, 8, 4, 0)], 1).astype(np.int64)
    out = tiles.copy()
    # Close the gaps, merge from the left, close the gaps again.
    def close(a):
        order = np.argsort(a == 0, axis=1, kind="stable")
        return np.take_along_axis(a, order, 1)
    out = close(out)
    free = np.ones(len(out), bool)  # the tile on the left is not itself a merge
    for i in range(3):
        same = free & (out[:, i] == out[:, i + 1]) & (out[:, i] > 0)
        out[same, i] = np.minimum(out[same, i] + 1, 15)
        out[same, i + 1] = 0
        free = ~same
    out = close(out)

    def pack(a):
        return ((a[:, 0] << 12) | (a[:, 1] << 8) | (a[:, 2] << 4) | a[:, 3]).astype(np.uint16)
    left = pack(out)
    mirror = pack(tiles[:, ::-1])
    right = mirror[left[mirror]]
    return left, right, _worth(tiles)


def _pack(board: Board) -> np.ndarray:
    return np.array([[(a << 12) | (b << 8) | (c << 4) | d for a, b, c, d in
                      (board[i:i + 4] for i in range(0, 16, 4))]], np.uint16)


def _turned(rows: np.ndarray) -> np.ndarray:
    """Rows become columns."""
    r = rows.astype(np.uint32)
    return np.stack([sum((((r[:, y] >> s) & 15) << (12 - 4 * y)) for y in range(4)) for s in (12, 8, 4, 0)],
                    1).astype(np.uint16)


def _moved(rows: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Every legal move of every board: (new boards, which board, which move).
    After up and down the board stays on its side, which is worth the same."""
    left, right, _ = _tables()
    side = _turned(rows)
    boards, parents, moves = [], [], []
    for n, (start, table) in enumerate(((rows, left), (rows, right), (side, left), (side, right))):
        new = table[start]
        legal = np.flatnonzero((new != start).any(1))
        boards.append(new[legal])
        parents.append(legal)
        moves.append(np.full(len(legal), n))
    return np.concatenate(boards), np.concatenate(parents), np.concatenate(moves)


def _spawned(rows: np.ndarray, fours: bool) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Every place a tile can appear: (new boards, which board, chance)."""
    boards, parents, chances = [], [], []
    empties = np.zeros(len(rows))
    for y in range(4):
        for shift in (12, 8, 4, 0):
            free = np.flatnonzero(((rows[:, y] >> shift) & 15) == 0)
            empties[free] += 1
            for tile, chance in ((1, 0.9), (2, 0.1)) if fours else ((1, 1.0),):
                new = rows[free]
                new[:, y] |= np.uint16(tile << shift)
                boards.append(new)
                parents.append(free)
                chances.append(np.full(len(free), chance))
    parent = np.concatenate(parents)
    return np.concatenate(boards), parent, np.concatenate(chances) / empties[parent]


def _value(rows: np.ndarray, budget: int) -> np.ndarray:
    """The worth of boards on which a new tile is about to appear."""
    fours = len(rows) < 4000
    spawned, at, chance = _spawned(rows, fours)
    after, parent, _ = _moved(spawned)
    best = np.full(len(spawned), LOST)
    if len(after):
        empty = sum(((after[:, y, None] >> np.array([0, 4, 8, 12])) & 15 == 0).sum() for y in range(4)) / len(after)
        if len(after) * max(empty, 1) * 3 <= budget:
            worth = _value(after, budget)
        else:
            table = _tables()[2]
            worth = table[after].sum(1) + table[_turned(after)].sum(1)
        np.maximum.at(best, parent, worth)
    return np.bincount(at, best * chance, len(rows))


def best_move(board: Board, budget: int = MAX_BOARDS) -> str:
    """'left', 'right', 'up' or 'down'; '' when no move is possible."""
    after, _, moves = _moved(_pack(board))
    if not len(after):
        return ""
    return MOVES[moves[int(np.argmax(_value(after, budget)))]]


def apply(board: Board, move: str) -> Board:
    """The board after a move, before the new tile appears."""
    out = [0] * 16
    for i in range(4):
        at = [4 * i + j if move in ("left", "right") else 4 * j + i for j in range(4)]
        if move in ("right", "down"):
            at.reverse()
        for spot, tile in zip(at, slide(tuple(board[k] for k in at))):
            out[spot] = tile
    return tuple(out)


def follows(before: Board, move: str, now: Board) -> bool:
    """True if `now` is `before` after this move with one new 2 or 4."""
    new = [(a, b) for a, b in zip(apply(before, move), now) if a != b]
    return len(new) == 1 and new[0][0] == 0 and new[0][1] in (1, 2)
