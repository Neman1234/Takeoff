"""The rules of chess: which moves are legal and what they lead to.

Squares are 0-63, a1 = 0, h1 = 7, h8 = 63. Moves are written like e2e4 or e7e8q.
"""

from __future__ import annotations

from dataclasses import dataclass

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
KNIGHT = ((1, 2), (2, 1), (2, -1), (1, -2), (-1, -2), (-2, -1), (-2, 1), (-1, 2))
STRAIGHT = ((1, 0), (0, 1), (-1, 0), (0, -1))
DIAGONAL = ((1, 1), (1, -1), (-1, -1), (-1, 1))
_CORNERS = {0: "Q", 7: "K", 56: "q", 63: "k"}


def name(square: int) -> str:
    return "abcdefgh"[square % 8] + str(square // 8 + 1)


def number(square: str) -> int:
    return "abcdefgh".index(square[0]) + (int(square[1]) - 1) * 8


def _step(square: int, dx: int, dy: int) -> int:
    x, y = square % 8 + dx, square // 8 + dy
    return y * 8 + x if 0 <= x < 8 and 0 <= y < 8 else -1


@dataclass(frozen=True)
class Position:
    board: str  # 64 characters from a1 to h8; "." is empty, white is upper case
    white: bool = True  # to move
    castling: str = "KQkq"
    passing: int = -1  # the square a pawn just jumped over
    quiet: int = 0  # half moves since a capture or a pawn move
    turn: int = 1

    @classmethod
    def from_fen(cls, fen: str) -> Position:
        rows, side, castling, passing, quiet, turn = fen.split()
        full = ["".join("." * int(c) if c.isdigit() else c for c in row) for row in rows.split("/")]
        return cls("".join(reversed(full)), side == "w", castling.strip("-"),
                   -1 if passing == "-" else number(passing), int(quiet), int(turn))

    def fen(self) -> str:
        rows = []
        for y in range(7, -1, -1):
            row = self.board[y * 8:y * 8 + 8]
            for n in range(8, 0, -1):
                row = row.replace("." * n, str(n))
            rows.append(row)
        return " ".join(("/".join(rows), "w" if self.white else "b", self.castling or "-",
                         "-" if self.passing < 0 else name(self.passing), str(self.quiet), str(self.turn)))

    def attacked(self, square: int, by_white: bool) -> bool:
        b = self.board
        side = str.upper if by_white else str.lower
        for dx in (-1, 1):
            at = _step(square, dx, -1 if by_white else 1)
            if at >= 0 and b[at] == side("p"):
                return True
        if any((at := _step(square, *d)) >= 0 and b[at] == side("n") for d in KNIGHT):
            return True
        for lines, pieces in ((STRAIGHT, "rq"), (DIAGONAL, "bq")):
            for d in lines:
                at, far = _step(square, *d), False
                while at >= 0:
                    if b[at] != ".":
                        if b[at] in side(pieces) or (not far and b[at] == side("k")):
                            return True
                        break
                    at, far = _step(at, *d), True
        return False

    def check(self) -> bool:
        king = self.board.find("K" if self.white else "k")
        return king >= 0 and self.attacked(king, not self.white)

    def _raw(self):
        b, white = self.board, self.white
        for at, piece in enumerate(b):
            if piece == "." or piece.isupper() != white:
                continue
            kind = piece.lower()
            if kind == "p":
                up = 1 if white else -1
                to = _step(at, 0, up)
                ends = []
                if to >= 0 and b[to] == ".":
                    ends.append(to)
                    if at // 8 == (1 if white else 6) and b[two := _step(at, 0, 2 * up)] == ".":
                        ends.append(two)
                for dx in (-1, 1):
                    to = _step(at, dx, up)
                    if to >= 0 and (to == self.passing or (b[to] != "." and b[to].isupper() != white)):
                        ends.append(to)
                for to in ends:
                    if to // 8 in (0, 7):
                        yield from (name(at) + name(to) + p for p in "qrbn")
                    else:
                        yield name(at) + name(to)
                continue
            steps = {"n": KNIGHT, "b": DIAGONAL, "r": STRAIGHT}.get(kind, STRAIGHT + DIAGONAL)
            for d in steps:
                to = _step(at, *d)
                while to >= 0:
                    if b[to] == "." or b[to].isupper() != white:
                        yield name(at) + name(to)
                    if b[to] != "." or kind in "nk":
                        break
                    to = _step(to, *d)
            if kind == "k" and at == (4 if white else 60) and not self.attacked(at, not white):
                for right, rook, empty, over in (("K", at + 3, (at + 1, at + 2), at + 1),
                                                 ("Q", at - 4, (at - 1, at - 2, at - 3), at - 1)):
                    if ((right if white else right.lower()) in self.castling and b[rook] == ("R" if white else "r")
                            and all(b[s] == "." for s in empty) and not self.attacked(over, not white)):
                        yield name(at) + name(at + 2 if right == "K" else at - 2)

    def play(self, move: str) -> Position:
        """What the move leads to. It is not checked."""
        a, z = number(move[:2]), number(move[2:4])
        b = list(self.board)
        piece, taken = b[a], b[z] != "."
        b[a], b[z] = ".", piece
        passing = -1
        if piece in "Pp":
            if z == self.passing:
                b[z + (-8 if self.white else 8)], taken = ".", True
            if abs(z - a) == 16:
                passing = (a + z) // 2
            if len(move) == 5:
                b[z] = move[4].upper() if self.white else move[4]
        elif piece in "Kk" and abs(z - a) == 2:
            rook = (z + 1, z - 1) if z > a else (z - 2, z + 1)
            b[rook[1]], b[rook[0]] = b[rook[0]], "."
        lost = {"K": "KQ", "k": "kq"}.get(piece, "") + _CORNERS.get(a, "") + _CORNERS.get(z, "")
        return Position("".join(b), not self.white, "".join(c for c in self.castling if c not in lost), passing,
                        0 if taken or piece in "Pp" else self.quiet + 1, self.turn + (not self.white))

    def moves(self) -> list[str]:
        """All legal moves."""
        king = "K" if self.white else "k"
        out = []
        for move in self._raw():
            after = self.play(move)
            if not after.attacked(after.board.index(king), not self.white):
                out.append(move)
        return out

    def led_to(self, board: str) -> str:
        """The legal move that leads to this board, or ''."""
        return next((m for m in self.moves() if self.play(m).board == board), "")


def seen(board: str, white: bool) -> Position:
    """A game joined in the middle. A king and rook still at home may castle."""
    rights = "".join(r for r, k, s in (("K", "K", 7), ("Q", "K", 0), ("k", "k", 63), ("q", "k", 56))
                     if board[4 if k == "K" else 60] == k and board[s] == ("R" if k == "K" else "r"))
    return Position(board, white, rights)
