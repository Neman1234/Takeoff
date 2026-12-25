"""Finds a 2048 board in a picture of a window and reads its tiles.

The board is found by the colour of its frame, and each tile is told by the shape
of its number, so size, zoom and tile colours do not matter. Anything unclear (a
moving tile, a menu over the board) reads as None rather than as a guess.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass

import numpy as np
from PIL import Image

from .shapes2048 import SHAPES

SHAPE = (48, 16)  # width and height a number is scaled to before comparing
MIN_WIDTH = 160
PITCH = 0.2445  # from one tile to the next, as a part of the board's width
SURE, AHEAD = 0.60, 0.05  # how alike a number must be, and how much more than the next best


@dataclass(frozen=True)
class Grid:
    """Where the board is, in pixels of the picture."""

    x: float  # its centre
    y: float
    size: float

    def spot(self, i: int) -> tuple[float, float]:
        p = self.size * PITCH
        return self.x + (i % 4 - 1.5) * p, self.y + (i // 4 - 1.5) * p


def _shapes() -> list[tuple[int, float, np.ndarray]]:
    out = []
    for tile, wide, bits in SHAPES:
        flat = np.unpackbits(np.frombuffer(base64.b85decode(bits), np.uint8)).astype(np.float32)
        out.append((tile, wide, _level(flat)))
    return out


def _level(flat: np.ndarray) -> np.ndarray:
    flat = flat - flat.mean()
    return flat / (np.linalg.norm(flat) or 1.0)


def _frames(image: np.ndarray) -> list[np.ndarray]:
    """Where the frame's colour is: of play2048.co (which shades it) and of the classic game."""
    r, g, b = (image[..., i].astype(np.int16) for i in range(3))
    new = (abs(r - 163) <= 25) & (abs(g - 141) <= 20) & (abs(b - 107) <= 21) & (r - g >= 8) & (g - b >= 6)
    classic = (abs(r - 187) <= 5) & (abs(g - 173) <= 5) & (abs(b - 160) <= 5)
    return [new, classic]


def _run(line: np.ndarray, at: int | None = None) -> tuple[int, int]:
    """The longest stretch of True, or the one that includes `at`."""
    edges = np.flatnonzero(np.diff(np.concatenate(([0], line.astype(np.int8), [0]))))
    if not len(edges):
        return 0, 0
    starts, ends = edges[::2], edges[1::2]
    if at is None:
        n = int(np.argmax(ends - starts))
    else:
        n = int(np.searchsorted(starts, at, "right")) - 1
        if n < 0 or ends[n] <= at:
            return 0, 0
    return int(starts[n]), int(ends[n])


def find(image: np.ndarray) -> Grid | None:
    """`image` is height x width x RGB."""
    for mask in _frames(image):
        tried: set[tuple[int, int]] = set()
        # A gap between two rows of tiles is a full line of frame from side to side.
        for y in np.flatnonzero(mask.sum(1) >= MIN_WIDTH):
            x0, x1 = _run(mask[y])
            wide = x1 - x0
            if wide < MIN_WIDTH or (x0 // 4, x1 // 4) in tried:
                continue
            inset = max(1, round(wide * 0.008))
            sides = [_run(mask[:, x], y) for x in (x0 + inset, x1 - 1 - inset)]
            # One side is enough: large tiles glow, which can hide the other.
            if whole := [(a + b) / 2 for a, b in sides if 0.8 * wide <= b - a <= 1.03 * wide]:
                return Grid((x0 + x1) / 2, sum(whole) / len(whole), float(wide))
            tried.add((x0 // 4, x1 // 4))
    return None


def _ink(image: np.ndarray, grid: Grid, i: int) -> np.ndarray | None:
    """How much each pixel around the middle of a tile differs from the tile."""
    x, y = grid.spot(i)
    p = grid.size * PITCH
    left, right, top, bottom = (round(v) for v in (x - 0.43 * p, x + 0.43 * p, y - 0.24 * p, y + 0.24 * p))
    if left < 0 or top < 0 or right > image.shape[1] or bottom > image.shape[0]:
        return None
    part = image[top:bottom, left:right].astype(np.float32)
    edge = max(1, round(0.035 * p))
    # Tiles are shaded from top to bottom, so compare each line with its own two ends.
    plain = (part[:, :edge].mean(1) + part[:, -edge:].mean(1)) / 2
    return abs(part - plain[:, None]).max(2)[:, edge:-edge]


def _shape(ink: np.ndarray) -> tuple[float, np.ndarray] | None:
    """The number cut out and scaled: (width / height, pixels). None on an empty spot."""
    strong = ink > max(40.0, ink.max() * 0.5)
    rows, columns = np.flatnonzero(strong.any(1)), np.flatnonzero(strong.any(0))
    if strong.mean() < 0.02 or not len(rows):
        return None
    cut = strong[rows[0]:rows[-1] + 1, columns[0]:columns[-1] + 1]
    small = Image.fromarray((cut * 255).astype(np.uint8)).resize(SHAPE, Image.Resampling.BOX)
    return cut.shape[1] / cut.shape[0], np.asarray(small, np.float32).ravel()


_known: list[tuple[int, float, np.ndarray]] = []


def read(image: np.ndarray, grid: Grid) -> tuple[int, ...] | None:
    """The 16 tiles as powers of two, or None if any of them is unclear."""
    if not _known:
        _known.extend(_shapes())
    out = []
    for i in range(16):
        ink = _ink(image, grid, i)
        if ink is None:
            return None
        if (shape := _shape(ink)) is None:
            if ink.max() > 40.0:  # not empty, and not a number either
                return None
            out.append(0)
            continue
        wide, pixels = shape
        pixels = _level(pixels)
        alike: dict[int, float] = {}
        for tile, usual, known in _known:
            if 0.8 < wide / usual < 1.25:
                alike[tile] = max(alike.get(tile, 0.0), float(known @ pixels))
        ranked = sorted(alike.items(), key=lambda kv: -kv[1])
        if not ranked or ranked[0][1] < SURE or (len(ranked) > 1 and ranked[0][1] - ranked[1][1] < AHEAD):
            return None
        out.append(ranked[0][0])
    return tuple(out)
