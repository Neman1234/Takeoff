"""Commands understood locally, with no model or network call.

Anything that is not an exact, unambiguous match returns None and goes to the
planner. The resulting commands still pass the safety gate.
"""

from __future__ import annotations

import re
import time

from .grammar import Command, Rejected, parse_keys

REPEAT_WINDOW_S = 20.0

_POLITE = re.compile(r"^(?:(?:hey\s+)?takeoff[,.\s]+|please\s+|(?:can|could) you\s+)+", re.I)
_TAIL = re.compile(r"[,\s]+(?:please|now|for me)$", re.I)
_NUMBERS = {"one": 1, "once": 1, "two": 2, "twice": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_SCROLL = re.compile(r"^(?:scroll|page)\s+(up|down)(?:\s+(a bit|a little|a lot|\w+)(?:\s+(?:times|notches|lines))?)?$", re.I)
_PRESS = re.compile(r"^(?:press|hit)\s+(.+)$", re.I)
_TYPE = re.compile(r"^type\s+(.+)$", re.I | re.S)
_OPEN = re.compile(r"^(?:open|launch|start)\s+(?:the\s+|my\s+)?([\w .'&+/:~@?=%#-]{2,80})$", re.I)
# "type a reply to Sam" and "open the second result" need the planner.
_TYPE_TASK = re.compile(r"^(?:an?|the|my|out|in|into|up|some|something)\b|\b(?:into|in the|then|and (?:press|send|hit|click))\b", re.I)
_OPEN_TASK = re.compile(
    r"\b(?:and|then|in|on|with|from|to|for|first|second|third|fourth|last|next|previous|this|that|it|"
    r"link|result|tab|file|email|message|menu|button|window|one)\b", re.I)

_KEYS = {
    "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab", "last tab": "ctrl+shift+tab",
    "new tab": "ctrl+t", "close tab": "ctrl+w", "close the tab": "ctrl+w", "close this tab": "ctrl+w",
    "reopen tab": "ctrl+shift+t", "zoom in": "ctrl+=", "zoom out": "ctrl+-", "reset zoom": "ctrl+0",
    "go back": "alt+left", "back": "alt+left", "go forward": "alt+right", "forward": "alt+right",
    "refresh": "f5", "reload": "f5", "undo": "ctrl+z", "redo": "ctrl+y", "copy": "ctrl+c",
    "paste": "ctrl+v", "cut": "ctrl+x", "select all": "ctrl+a", "save": "ctrl+s", "find": "ctrl+f",
    "switch window": "alt+tab", "show desktop": "win+d", "full screen": "f11", "fullscreen": "f11",
}
_CLICKS = {"click": "click", "click here": "click", "double click": "double",
           "double-click": "double", "right click": "right", "right-click": "right"}
_AGAIN = {"again", "do it again", "do that again", "repeat", "repeat that", "once more", "more"}

STOP = {"stop", "stop it", "cancel", "cancel that", "never mind", "nevermind", "quiet", "be quiet",
        "shut up", "halt", "abort", "stop talking", "that's enough"}
RESUME = {"continue", "go on", "resume", "keep going", "carry on"}
YES = {"yes", "yeah", "yep", "yes please", "confirm", "do it", "go ahead", "allow", "allow it", "sure",
       "ok", "okay", "yes do it", "yes go ahead"}
NO = {"no", "nope", "don't", "do not", "deny", "no thanks", "no don't"} | STOP


def clean(text: str) -> str:
    text = _POLITE.sub("", text.strip())
    text = text.strip(" .!,?")
    return _TAIL.sub("", text).strip()


def word(text: str) -> str:
    """Normalized form for matching against the word sets above."""
    return clean(text).lower().replace("’", "'").replace(",", "")


def _spoken_combo(text: str) -> str:
    text = text.lower()
    text = re.sub(r"\bpage (up|down)\b", r"page\1", text)
    text = re.sub(r"\b(up|down|left|right) arrow\b", r"\1", text)
    text = re.sub(r"\s+key$", "", text)
    return re.sub(r"\s*(?:\+|\bplus\b|\band\b)\s*|\s+", "+", text.strip())


class Instant:
    def __init__(self):
        self._last: Command | None = None
        self._last_t = 0.0

    def parse(self, text: str, now: float | None = None) -> Command | None:
        now = time.monotonic() if now is None else now
        said = clean(text)
        low = said.lower()
        if low in _AGAIN:
            fresh = self._last is not None and now - self._last_t <= REPEAT_WINDOW_S
            command = self._last if fresh else None
        else:
            command = self._match(said, low)
        if command is not None and command.verb in ("scroll", "press", "click"):
            self._last, self._last_t = command, now
        elif command is not None:
            self._last = None
        return command

    def _match(self, said: str, low: str) -> Command | None:
        if low in _KEYS:
            return Command("press", keys=parse_keys(_KEYS[low]))
        if low in _CLICKS:
            return Command(_CLICKS[low])  # no coordinates: at the pointer
        if m := _SCROLL.match(low):
            n = {None: 5, "a bit": 2, "a little": 2, "a lot": 15}.get(m[2])
            if n is None:
                n = int(m[2]) if m[2].isdigit() else _NUMBERS.get(m[2])
                if not n:
                    return None
            n = max(1, min(30, n))
            return Command("scroll", amount=n if m[1] == "down" else -n)
        if m := _PRESS.match(low):
            try:
                return Command("press", keys=parse_keys(_spoken_combo(m[1])))
            except Rejected:
                return None
        if m := _TYPE.match(said):
            body = m[1].strip()
            quoted = re.fullmatch(r'["“](.+)["”]', body, re.S)
            if quoted:
                return Command("type", text=quoted[1][:2000])
            if _TYPE_TASK.search(body):
                return None
            return Command("type", text=body[:2000])
        if m := _OPEN.match(said):
            name = m[1].strip()
            if _OPEN_TASK.search(name):
                return None
            return Command("open", text=name)
        return None
