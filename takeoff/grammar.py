"""The command language: one command per line, parsed as each line completes.

Coordinates are 0-1000 on both axes of the captured monitor, so they do not
depend on how a model or provider rescales the screenshot.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

GRID = 1000
MAX_TYPE = 2000
MAX_LINE = 8000

POINTING = {"click", "double", "right"}
ACTING = POINTING | {"type", "press", "scroll", "drag", "open", "document", "browse"}

KEYS = {
    "enter", "tab", "esc", "space", "backspace", "delete", "insert", "home", "end",
    "pageup", "pagedown", "up", "down", "left", "right", "ctrl", "alt", "shift", "win",
    *(f"f{i}" for i in range(1, 13)),
}
KEY_ALIASES = {
    "return": "enter", "escape": "esc", "control": "ctrl", "cmd": "ctrl", "command": "ctrl",
    "option": "alt", "windows": "win", "super": "win", "meta": "win", "del": "delete",
    "page_up": "pageup", "page_down": "pagedown", "pgup": "pageup", "pgdn": "pagedown",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "plus": "+", "minus": "-", "spacebar": "space",
}
MODIFIERS = ("ctrl", "alt", "shift", "win")


@dataclass(frozen=True)
class Command:
    verb: str
    element: int | None = None
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    text: str = ""  # typed text, spoken text, summary, or name to open
    label: str = ""  # what the planner says it is clicking
    keys: tuple[str, ...] = ()
    amount: int = 0  # scroll notches (positive is down) or milliseconds to wait
    args: tuple[str, ...] = ()  # what a connector is asked; its name and action are in `text`
    doc: dict | None = field(default=None, compare=False, repr=False)  # the written document: title, style, accent, body

    @property
    def acts(self) -> bool:
        return self.verb in ACTING

    def public(self) -> str:
        """For logs and the HUD: never includes typed text."""
        where = f" #{self.element}" if self.element is not None else ""
        if self.verb == "type":
            return f"type{where} [{len(self.text)} chars]"
        if self.verb == "press":
            return "press " + "+".join(self.keys)
        if self.verb in POINTING:
            spot = where or (f" {self.x} {self.y}" if self.x is not None else "")
            return f"{self.verb}{spot}" + (f' "{self.label}"' if self.label else "")
        if self.verb == "scroll":
            return f"scroll {'down' if self.amount > 0 else 'up'} {abs(self.amount)}"
        if self.verb == "drag":
            return f"drag {self.x} {self.y} {self.x2} {self.y2}"
        if self.verb == "wait":
            return f"wait {self.amount}"
        if self.verb == "browse":  # an address can hold a whole email
            return "browse " + re.sub(r"^https?://|[?#].*$", "", self.text, flags=re.S)[:80]
        if self.verb == "note":
            return "note"
        if self.verb == "use":
            return f"use {self.text}" + (f" {quote(self.args[0][:80])}" if self.args else "")
        return f'{self.verb} "{self.text}"' if self.text else self.verb


class Rejected(ValueError):
    pass


_QUOTED = r'"((?:[^"\\]|\\.)*)"'
_POINT = re.compile(rf"^(click|double|right)\s+(?:#(\d+)|(\d+)[ ,]+(\d+))(?:\s+{_QUOTED})?$", re.I)
_TYPE = re.compile(rf"^type(?:\s+#(\d+))?\s+{_QUOTED}$", re.I | re.S)
_PRESS = re.compile(r"^press\s+(\S+)$", re.I)
_SCROLL = re.compile(r"^scroll\s+(up|down)(?:\s+(\d+))?(?:\s+at\s+(\d+)[ ,]+(\d+))?$", re.I)
_DRAG = re.compile(r"^drag\s+(\d+)[ ,]+(\d+)\s+(\d+)[ ,]+(\d+)$", re.I)
_WAIT = re.compile(r"^wait\s+(\d+)$", re.I)
_SAYING = re.compile(rf"^(say|done|open|document|browse|note)\s+{_QUOTED}$", re.I | re.S)
# Models often leave out "use"; the dot makes it clear anyway.
_USE = re.compile(rf"^(?:use\s+)?([a-z]\w*\.[a-z]\w*)((?:\s+{_QUOTED})*)$", re.I | re.S)
_ESCAPES = {"n": "\n", "t": "\t", "r": "", '"': '"', "\\": "\\"}


def unquote(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m[1], m[0]), text, flags=re.S)


def quote(text: str) -> str:
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + text.replace("\r", "").replace("\n", "\\n").replace("\t", "\\t") + '"'


def parse_keys(combo: str) -> tuple[str, ...]:
    combo = combo.strip().lower()
    parts = ["+"] if combo == "+" else combo.replace("++", "+plus").split("+")
    keys = [KEY_ALIASES.get(p, p) for p in parts]
    for k in keys:
        if k not in KEYS and not (len(k) == 1 and k.isprintable() and not k.isspace()):
            raise Rejected(f"unknown key {k!r}")
    mods = [k for k in MODIFIERS if k in keys]
    rest = [k for k in keys if k not in MODIFIERS]
    if len(rest) > 1 or len(set(keys)) != len(keys):
        raise Rejected("press takes modifiers and one key")
    return tuple(mods + rest)


def _grid(*values: str) -> list[int]:
    out = [int(v) for v in values]
    if any(v > GRID for v in out):
        raise Rejected("coordinates must be 0-1000")
    return out


def parse_line(line: str) -> Command:
    line = line.strip()
    if len(line) > MAX_LINE:
        raise Rejected("line too long")
    if m := _POINT.match(line):
        verb, element, x, y, label = m.groups()
        label = unquote(label or "")
        if element is not None:
            return Command(verb.lower(), element=int(element), label=label)
        gx, gy = _grid(x, y)
        return Command(verb.lower(), x=gx, y=gy, label=label)
    if m := _TYPE.match(line):
        text = unquote(m[2])
        if not text:
            raise Rejected("nothing to type")
        if len(text) > MAX_TYPE:
            raise Rejected(f"type at most {MAX_TYPE} characters per line")
        return Command("type", element=int(m[1]) if m[1] else None, text=text)
    if m := _PRESS.match(line):
        return Command("press", keys=parse_keys(m[1]))
    if m := _SCROLL.match(line):
        n = max(1, min(30, int(m[2] or 3)))
        x, y = _grid(m[3], m[4]) if m[3] else (None, None)
        return Command("scroll", x=x, y=y, amount=n if m[1].lower() == "down" else -n)
    if m := _DRAG.match(line):
        x, y, x2, y2 = _grid(*m.groups())
        return Command("drag", x=x, y=y, x2=x2, y2=y2)
    if m := _WAIT.match(line):
        return Command("wait", amount=min(5000, int(m[1])))
    if m := _SAYING.match(line):
        return Command(m[1].lower(), text=unquote(m[2]).strip())
    if m := _USE.match(line):
        args = tuple(unquote(a).strip() for a in re.findall(_QUOTED, m[2], re.S))
        while args and not args[-1]:
            args = args[:-1]
        return Command("use", text=m[1].lower(), args=args)
    if line.lower() in ("look", "done"):
        return Command(line.lower())
    raise Rejected("not a command")


class LineSplitter:
    """Turns streamed text into complete lines, dropping reasoning and code fences."""

    def __init__(self):
        self._buf = ""
        self._thinking = False

    def feed(self, chunk: str) -> list[str]:
        self._buf += chunk
        *lines, self._buf = self._buf.split("\n")
        return self._keep(lines)

    def close(self) -> list[str]:
        last, self._buf = self._buf, ""
        return self._keep([last])

    def _keep(self, lines: list[str]) -> list[str]:
        out = []
        for line in lines:
            line = line.strip()
            if line.startswith("<think>"):
                self._thinking = True
            if self._thinking:
                if "</think>" not in line:
                    continue
                self._thinking = False
                line = line.split("</think>", 1)[1].strip()
            if line and not line.startswith("```"):
                out.append(line)
        return out
