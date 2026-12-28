"""The built-in chess game: the user against Gambit, on the Chess page.

Chess is a quiet game: nothing here is ever read aloud, whatever the settings say."""

from __future__ import annotations

import json
import logging
import random
import time
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import Property, QObject, Signal, Slot

from .. import config
from . import chesstalk as talk
from .chessrules import START, Position, name, number

log = logging.getLogger("takeoff.chess")
SECONDS = (0.0, 0.0, 0.4, 3.0)  # Hard and Strongest just think; the others also slip
SLIPS = ((250, 170.0), (1500, 55.0))  # Easy, Medium: positions looked at per move, and how far off its judgement is
PAUSE_S = 0.5  # an answer at once feels like a machine
HINT_S = 1.5


def drawn(pos: Position, before: list[str]) -> str:
    """`before` has the positions so far without their counters."""
    left = sorted(pos.board.replace(".", "").lower())
    if left in (["k", "k"], ["b", "k", "k"], ["k", "k", "n"]):
        return "Draw: nobody has enough pieces left to win"
    if pos.quiet >= 100:
        return "Draw: 50 moves without a capture or a pawn move"
    if before.count(key(pos)) >= 3:
        return "Draw: the same position came up three times"
    return ""


def key(pos: Position) -> str:
    return " ".join(pos.fen().split()[:4])


def choose(engine, moves: list[str], pos: Position, level: int) -> str:
    """Gambit's move at this level."""
    if move := engine.book(moves):
        return move
    if level >= 2:
        return engine.best(START, moves, SECONDS[level]).move
    nodes, off = SLIPS[level]
    best, top = "", -1e9
    for move in pos.moves():
        after = pos.play(move)
        if after.moves():
            score = -engine.best(after.fen(), [], 0.3, nodes).score
        else:
            score = 30000 if after.check() else 0
        if (score := score + random.gauss(0, off)) > top:
            best, top = move, score
    return best


class ChessGame(QObject):
    changed = Signal()
    moved = Signal(int, int)  # a piece to slide from one square to another
    asked = Signal()  # show the page
    _answered = Signal(int, str, str)  # from the engine's thread

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pool = ThreadPoolExecutor(1, "chess")  # the engine is used from this one thread only
        self.engine = None
        self.level, self.white = 1, True
        self.n = 0  # grows with every change, so that an old answer is ignored
        self._answered.connect(self._answer)
        self._reset()
        self._load()

    # --- the game ----------------------------------------------------------------

    def _reset(self) -> None:
        self.moves: list[str] = []
        self.line = [Position.from_fen(START)]
        self.sans: list[str] = []
        self.sel, self.promoting, self.hint = -1, "", ""
        self.note = self.result = ""
        self.busy = False
        self.flipped = not self.white

    @property
    def pos(self) -> Position:
        return self.line[-1]

    @property
    def mine(self) -> bool:
        return self.pos.white == self.white and not self.result

    def _push(self, move: str) -> None:
        self.sans.append(talk.san(self.pos, move))
        self.line.append(self.pos.play(move))
        self.moves.append(move)
        self.sel, self.promoting, self.hint, self.note = -1, "", "", ""
        self.n += 1
        self.result = self._end()

    def _end(self) -> str:
        if not self.pos.moves():
            if not self.pos.check():
                return "Draw by stalemate"
            return "Checkmate. Takeoff wins" if self.pos.white == self.white else "Checkmate. You win!"
        return drawn(self.pos, [key(p) for p in self.line])

    def _load(self) -> None:
        try:
            saved = json.loads((config.HOME / "chess.json").read_text("utf-8"))
            level, white, moves = int(saved["level"]), bool(saved["white"]), list(saved["moves"])
            self.level, self.white = min(max(level, 0), 3), white
            self._reset()
            for move in moves:
                if move not in self.pos.moves():
                    raise ValueError(move)
                self._push(move)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.info("the saved chess game was not used: %s", e)
            self._reset()

    def _save(self) -> None:
        try:
            config.HOME.mkdir(parents=True, exist_ok=True)
            (config.HOME / "chess.json").write_text(json.dumps({"level": self.level, "white": self.white, "moves": self.moves}), "utf-8")
        except OSError as e:
            log.info("could not save the chess game: %s", e)

    # --- the engine ----------------------------------------------------------------

    def think(self) -> None:
        """Let Gambit move if it is its turn."""
        if not self.result and not self.mine and not self.busy:
            self._ask("move")

    def _ask(self, kind: str) -> None:
        self.busy = True
        self.changed.emit()
        n, moves, pos, level = self.n, list(self.moves), self.pos, self.level

        def work():
            began = time.monotonic()
            try:
                if self.engine is None:
                    from .chessengine import Engine

                    self.engine = Engine()
                if n != self.n:  # the user went on meanwhile
                    return
                if kind == "hint":
                    move = self.engine.best(START, moves, HINT_S).move
                else:
                    move = choose(self.engine, moves, pos, level)
                    time.sleep(max(0.0, PAUSE_S - (time.monotonic() - began)))
            except Exception as e:
                log.exception("the chess engine failed")
                kind_, move = "error", str(e)
            else:
                kind_ = kind
            try:
                self._answered.emit(n, kind_, move)
            except RuntimeError:
                pass  # Takeoff was closed

        self.pool.submit(work)

    def _answer(self, n: int, kind: str, move: str) -> None:
        if n != self.n:
            return
        self.busy = False
        if kind == "error" or move not in self.pos.moves():
            self.note = "The chess engine has a problem. Try a new game."
        elif kind == "hint":
            self.hint = move
            self.note = f"Try {talk.san(self.pos, move)}"
        else:
            self._made(move)
            return
        self.changed.emit()

    def _made(self, move: str, slide: bool = True) -> None:
        self._push(move)
        self._save()
        self.changed.emit()
        if slide:
            self.moved.emit(number(move[:2]), number(move[2:4]))

    def _user(self, move: str, slide: bool = True) -> None:
        self.busy = False  # a hint that was on its way is ignored
        self._made(move, slide)
        self.think()

    # --- what the page shows ---------------------------------------------------------

    def _status(self) -> str:
        if self.result:
            return self.result
        if self.note:
            return self.note
        if not self.mine:
            return "Takeoff is thinking"
        return "Check! Your move" if self.pos.check() else "Your move"

    def _view(self) -> dict:
        pos, last = self.pos, self.moves[-1] if self.moves else ""
        return {
            "board": pos.board, "flipped": self.flipped, "white": self.white, "level": self.level, "mine": self.mine,
            "sel": self.sel, "targets": [number(m[2:4]) for m in pos.moves() if number(m[:2]) == self.sel] if self.sel >= 0 else [],
            "last": [number(last[:2]), number(last[2:4])] if last else [], "hint": [number(self.hint[:2]), number(self.hint[2:4])] if self.hint else [],
            "check": pos.board.find("K" if pos.white else "k") if pos.check() else -1, "promoting": bool(self.promoting),
            "status": self._status(), "over": bool(self.result), "busy": self.busy, "ply": len(self.moves),
            "rows": [[str(i // 2 + 1) + ".", *self.sans[i:i + 2]] for i in range(0, len(self.sans), 2)],
        }

    view = Property("QVariantMap", _view, notify=changed)
    levels = Property("QVariantList", lambda s: list(talk.LEVELS), constant=True)

    # --- what the user does -------------------------------------------------------------

    @Slot(int, bool)
    def tap(self, square: int, dragged: bool = False) -> None:
        if not self.mine or self.promoting or not 0 <= square < 64:
            return
        move = name(self.sel) + name(square) if self.sel >= 0 else ""
        legal = self.pos.moves()
        if move and move in legal:
            self._user(move, not dragged)
            return
        if move and move + "q" in legal:
            self.promoting = move
        else:
            piece = self.pos.board[square]
            own = piece != "." and piece.isupper() == self.white
            self.sel = square if own and (square != self.sel or dragged) else self.sel if dragged else -1
        self.changed.emit()

    @Slot(str)
    def promote(self, piece: str) -> None:
        move, self.promoting = self.promoting, ""
        if move and piece and move + piece in self.pos.moves():
            self._user(move + piece)
            return
        self.sel = -1
        self.changed.emit()

    @Slot(int, bool)
    def newGame(self, level: int, white: bool) -> None:
        self.level, self.white = min(max(level, 0), 3), white
        self.n += 1
        self._reset()
        self._save()
        self.changed.emit()
        self.think()

    @Slot(int)
    def setLevel(self, level: int) -> None:
        """Counts from the next move on."""
        self.level = min(max(level, 0), 3)
        self._save()
        self.changed.emit()

    @Slot()
    def undo(self) -> None:
        """Back to the user's last turn."""
        if self.result.startswith("You resigned"):
            back = 0
        else:
            back = 2 if self.pos.white == self.white else 1
        if len(self.moves) < back:
            return
        keep, flipped = self.moves[:len(self.moves) - back], self.flipped
        self.n += 1
        self._reset()
        self.flipped = flipped
        for move in keep:
            self._push(move)
        self._save()
        self.changed.emit()
        self.think()

    @Slot()
    def flip(self) -> None:
        self.flipped = not self.flipped
        self.changed.emit()

    @Slot()
    def resign(self) -> None:
        if self.moves and not self.result:
            self.n += 1
            self.busy, self.sel, self.promoting = False, -1, ""
            self.result = "You resigned. Takeoff wins"
            self.changed.emit()

    @Slot()
    def hintMe(self) -> None:
        if self.mine and not self.busy:
            self.note = "Looking for a good move"
            self._ask("hint")

    def hear(self, text: str) -> None:
        """What was said about the game, from the controller."""
        if not (wish := talk.spoken(text)) and not (order := talk.command(text)):
            level, white = talk.level(text), talk.colour(text)
            if level is not None or white is not None or "new" in text.lower().split() or self.result:
                self.newGame(self.level if level is None else level, self.white if white is None else white)
            self.asked.emit()
            self.think()
            return
        if not wish:
            {"undo": self.undo, "hint": self.hintMe, "flip": self.flip, "resign": self.resign,
             "new": lambda: self.newGame(self.level, self.white)}[order]()
            return
        if not self.mine:
            if not self.result:
                self.note = "Wait for Takeoff's move"
                self.changed.emit()
            return
        fits = talk.matching(self.pos, wish)
        if len(fits) == 1:
            self._user(fits[0])
            return
        self.note = "You can't play that move" if not fits else "Which one? Say where it starts, like “" + fits[0][:2] + " to " + fits[0][2:4] + "”"
        self.changed.emit()

    def close(self) -> None:
        self.n += 1
        self.pool.shutdown(wait=False, cancel_futures=True)
