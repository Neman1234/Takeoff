"""The words of the built-in chess game: what the user says, and how moves are written."""

from __future__ import annotations

import re

from .chessrules import Position, number

LEVELS = ("Easy", "Medium", "Hard", "Strongest")
_LEVEL = ((3, r"strongest|hardest|toughest|master|grandmaster|impossible|best"), (2, r"hard|strong|tough|difficult|advanced"),
          (1, r"medium|normal|intermediate|average"), (0, r"easy|easiest|easier|beginner|weak"))
_ONLINE = re.compile(r"\bchess ?\.? ?(?:dot )?com\b|\bbots?\b|\bonline\b|\bwebsite\b", re.I)
_COMMANDS = (("undo", r"(?:please )?(?:undo|take (?:it |that |my move )?back|go back)(?: (?:my|that|the last) move)?"),
             ("hint", r"(?:give me a |a )?hint|help me|what should i (?:play|do|move)|what is the best move|what's the best move|best move"),
             ("new", r"(?:start a |play a )?new game|start over|play again|rematch|another game|restart(?: the game)?"),
             ("flip", r"(?:flip|turn)(?: the)? board(?: around)?|flip"), ("resign", r"(?:i )?(?:resign|give up)"))
_NUMBERS = {"one": "1", "won": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8", "ate": "8"}
_FILES = {"see": "c", "sea": "c", "bee": "b", "be": "b", "dee": "d", "eff": "f", "gee": "g", "aitch": "h", "hey": "a", "ay": "a"}
_PIECES = {"pawn": "p", "pond": "p", "night": "n", "knight": "n", "horse": "n", "bishop": "b", "rook": "r", "brook": "r", "castle": "r",
           "queen": "q", "king": "k"}
_FILLER = {"to", "too", "takes", "take", "captures", "x", "on", "from", "move", "my", "the", "please", "at", "and", "piece", "play", "check",
           "promote", "becomes", "a", "side", "in", "with", "goes"}


def online(text: str) -> bool:
    return bool(_ONLINE.search(text))


def opening(text: str) -> bool:
    return bool(re.fullmatch(r"\W*(?:please )?(?:(?:open|show|start|go to|let's play)(?: me)?(?: the| a| my)? ?)?chess(?: game| board| page)?(?: please)?\W*", text, re.I))


def level(text: str) -> int | None:
    return next((n for n, words in _LEVEL if re.search(rf"\b(?:{words})\b", text, re.I)), None)


def colour(text: str) -> bool | None:
    """True for white, False for black."""
    m = re.search(r"\b(?:as|with|i(?:'m| am)|be|play|playing)(?: the)? (white|black)\b", text, re.I)
    return m[1].lower() == "white" if m else None


def command(text: str) -> str:
    said = re.sub(r"[^\w' ]", "", text).strip()
    return next((kind for kind, words in _COMMANDS if re.fullmatch(words, said, re.I)), "")


def spoken(text: str) -> dict | None:
    """A move as people say it: "knight to f3", "e2 e4", "castle", "queen takes d5"."""
    said = re.sub(r"[^a-z0-9 ]", " ", text.lower().replace("-", " ")).strip()
    if m := re.fullmatch(r"(?:please )?(?:i )?(?:castles?|castling)(?: (?:on the )?(king|queen|short|long)(?:s)?(?: ?side)?)?|(?:o o|0 0)( o| 0)?", said):
        return {"castle": "long" if m[1] in ("queen", "long") or m[2] else "short" if m[1] else "any"}
    words = said.split()
    tokens = []
    for i, w in enumerate(words):
        file = w if re.fullmatch("[a-h]", w) else _FILES.get(w, "")
        after = words[i + 1] if i + 1 < len(words) else ""
        if file and (after in _NUMBERS or re.fullmatch("[1-8]", after) or after == "for" or (after in ("to", "too") and i + 2 == len(words))):
            tokens.append(file)
        elif tokens and re.fullmatch("[a-h]", tokens[-1]):  # the rank that belongs to it
            tokens[-1] += _NUMBERS.get(w) or {"for": "4", "to": "2", "too": "2"}.get(w, w)
        else:
            tokens.append(w)
    squares = [t for t in tokens if re.fullmatch("[a-h][1-8]", t)]
    pieces = [_PIECES[t] for t in tokens if t in _PIECES]
    rest = [t for t in tokens if t not in squares and t not in _PIECES and t not in _FILLER]
    joined = [t for t in rest if re.fullmatch("[a-h][1-8][a-h][1-8]", t)]
    if joined and not squares:
        squares, rest = [joined[0][:2], joined[0][2:]], [t for t in rest if t != joined[0]]
    if rest or not 1 <= len(squares) <= 2:
        return None
    turned = re.search(r"\b(?:promote|becomes|queen$|rook$|bishop$|knight$)", said)
    return {"piece": pieces[0] if pieces and words.index(next(w for w in words if w in _PIECES)) < len(words) - 1 else "",
            "from": squares[0] if len(squares) == 2 else "", "to": squares[-1], "promote": pieces[-1] if pieces and turned else "q"}


def matching(pos: Position, wish: dict) -> list[str]:
    """The legal moves that fit what was said."""
    legal = pos.moves()
    if "castle" in wish:
        ends = {"short": "g", "long": "c"}.get(wish["castle"], "gc")
        return [m for m in legal if pos.board[number(m[:2])] in "Kk" and m[0] == "e" and m[2] in ends and abs(number(m[:2]) - number(m[2:4])) == 2]
    fits = [m for m in legal if m[2:4] == wish["to"] and (not wish["from"] or m[:2] == wish["from"])
            and (not wish["piece"] or pos.board[number(m[:2])].lower() == wish["piece"])
            and (len(m) == 4 or m[4] == (wish["promote"] if wish["promote"] in ("q", "r", "b", "n") else "q"))]
    if len(fits) > 1 and not wish["piece"] and not wish["from"]:  # "e4" alone means the pawn
        fits = [m for m in fits if pos.board[number(m[:2])] in "Pp"] or fits
    return fits


def san(pos: Position, move: str) -> str:
    """Chess notation, such as Nxf3+."""
    piece, a, z = pos.board[number(move[:2])].lower(), number(move[:2]), number(move[2:4])
    after = pos.play(move)
    end = ("+" if after.moves() else "#") if after.check() else ""
    if piece == "k" and abs(a - z) == 2:
        return ("O-O" if z > a else "O-O-O") + end
    takes = pos.board[z] != "." or (piece == "p" and z == pos.passing)
    if piece == "p":
        return (move[0] + "x" if takes else "") + move[2:4] + ("=" + move[4].upper() if len(move) == 5 else "") + end
    twins = [m[:2] for m in pos.moves() if m[2:4] == move[2:4] and m[:2] != move[:2] and pos.board[number(m[:2])].lower() == piece]
    which = "" if not twins else move[0] if all(t[0] != move[0] for t in twins) else move[1] if all(t[1] != move[1] for t in twins) else move[:2]
    return piece.upper() + which + ("x" if takes else "") + move[2:4] + end
