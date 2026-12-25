"""Talk keys, the emergency stop and pointer takeover.

Polls key state instead of installing global hooks: a Python hook would sit in
the path of every key and mouse event on the PC and could make input lag.
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from ctypes import wintypes
from typing import Callable

from . import win32
from .executor import DRIFT_PX, Executor

log = logging.getLogger("takeoff.keys")
VK_SPACE, VK_CTRL, VK_ESC = 0x20, 0x11, 0x1B
DOUBLE_ESC_S = 1.0
POLL_S = 0.01


class Keys(threading.Thread):
    """`on_event`: 'talk', 'release', 'panic' or 'takeover'."""

    def __init__(self, executor: Executor, on_event: Callable[[str], None]):
        super().__init__(name="keys", daemon=True)
        self.executor, self.on_event = executor, on_event
        self.guard_mouse = False  # set while a Drive task runs
        self.window = 0  # the last foreground window that is not ours
        self.owns_hotkey = False
        self._quit = threading.Event()

    def stop(self) -> None:
        self._quit.set()

    def _task_window(self, front: int) -> int:
        """The window a task is about: the one in front, or the app used just
        before when that is only the taskbar or the empty desktop."""
        if not win32.is_taskbar(front) and not win32.is_desktop(front):
            return front
        user32 = win32.user32
        if self.window and user32.IsWindow(self.window) and not user32.IsIconic(self.window):
            return self.window
        return win32.app_window(os.getpid()) or front

    def run(self) -> None:
        user32 = win32.user32
        # Ctrl+Space without auto-repeat. Registering it keeps the space out of the app in front.
        self.owns_hotkey = bool(user32.RegisterHotKey(None, 1, 0x4002, VK_SPACE))
        if not self.owns_hotkey:
            log.warning("another program owns Ctrl+Space; it will also react to it")
        message = wintypes.MSG()
        talking = esc_was_down = False
        last_esc = -10.0
        down = lambda vk: bool(user32.GetAsyncKeyState(vk) & 0x8000)  # noqa: E731
        try:
            while not self._quit.wait(POLL_S):
                pressed = False
                while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                    pressed = pressed or message.message == 0x312
                combo = down(VK_CTRL) and down(VK_SPACE)
                if not talking and (pressed or (combo and not self.owns_hotkey)):
                    talking = True
                    self.on_event("talk")
                elif talking and not combo:
                    talking = False
                    self.on_event("release")

                self.executor.user_did(self.executor.presence.poll())

                now = time.monotonic()
                esc = down(VK_ESC)
                if esc and not esc_was_down and now - self.executor.esc_sent_at > 0.25:
                    if now - last_esc <= DOUBLE_ESC_S:
                        last_esc = -10.0
                        self.on_event("panic")
                    else:
                        last_esc = now
                esc_was_down = esc

                if self.guard_mouse and self.executor.pointer.drift() > DRIFT_PX:
                    self.guard_mouse = False
                    self.on_event("takeover")

                front = win32.foreground()
                if front and front != self.window and win32.pid(front) != os.getpid():
                    self.window = self._task_window(front)
        finally:
            user32.UnregisterHotKey(None, 1)
