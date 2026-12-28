"""Gambit, the user's own chess engine: move search with a small neural network.

It is WebAssembly, so it runs here on the PC, in a sandbox that can reach nothing.
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from pathlib import Path

FILES = Path(__file__).with_name("gambit")
BOOK_MOVES = 12  # half moves at most from the opening lines


@dataclass(frozen=True)
class Choice:
    move: str
    score: int = 0  # hundredths of a pawn, for the side to move
    depth: int = 0
    nodes: int = 0


class Engine:
    def __init__(self):
        import wasmtime  # takes a moment, so only when chess is played

        self._lock = threading.Lock()
        engine = wasmtime.Engine()
        self._store = store = wasmtime.Store(engine)
        module = wasmtime.Module.from_file(engine, str(FILES / "gambit.wasm"))
        clock = wasmtime.Func(store, wasmtime.FuncType([], [wasmtime.ValType.f64()]), lambda: time.perf_counter() * 1000)
        self._x = x = wasmtime.Instance(store, module, [clock]).exports(store)
        net = (FILES / "gambit.net").read_bytes()
        if len(net) != x["nets"](store):
            raise RuntimeError("the chess network does not fit the engine")
        x["memory"].write(store, net, x["netp"](store))
        x["init"](store)
        self._book = [line.split() for line in (FILES / "openings.txt").read_text("ascii").splitlines()]

    def new_game(self) -> None:
        with self._lock:
            self._x["newgame"](self._store)

    def book(self, moves: list[str]) -> str:
        n = len(moves)
        if n >= BOOK_MOVES:
            return ""
        known = [line[n] for line in self._book if len(line) > n and line[:n] == moves]
        return random.choice(known) if known else ""

    def best(self, start: str, moves: list[str], seconds: float, nodes: int = 0) -> Choice:
        """The best move after `moves` from the position `start` (FEN)."""
        x, store = self._x, self._store
        with self._lock:
            at, memory = x["io"](store), x["memory"]
            memory.write(store, f"{start}|{' '.join(moves)}\0".encode("ascii"), at)
            x["pos"](store)
            x["go"](store, seconds * 600.0, seconds * 1000.0, 0, float(nodes))
            move, score, depth, count, *_ = bytes(memory.read(store, at, at + 65536)).split(b"\0", 1)[0].decode().split()
        return Choice(move, int(float(score)), int(float(depth)), int(float(count)))
