"""Tells the user's own typing and clicking apart from Takeoff's."""

from __future__ import annotations

import time

from . import win32

OURS_MS = 50  # input seen this soon after Takeoff sent some is taken for its own


class Presence:
    def __init__(self):
        self.active_at = float("-inf")  # monotonic time of the user's last input
        self._tick = self._pos = None
        self._held = False

    def idle(self) -> float:
        return time.monotonic() - self.active_at

    def poll(self) -> str:
        """What the user just did: 'key' (or the wheel), 'button', 'move' or ''."""
        tick, pos, held = win32.last_input_tick(), win32.cursor(), win32.buttons_held()
        fresh, moved = self._tick not in (None, tick), pos != self._pos
        pressed = held or self._held
        self._tick, self._pos, self._held = tick, pos, held
        if not fresh or (tick - win32.sent_tick) & 0xFFFFFFFF <= OURS_MS:
            return ""
        self.active_at = time.monotonic()
        return "button" if pressed else "move" if moved else "key"
