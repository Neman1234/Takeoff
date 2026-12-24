"""Speech output with the voices built into Windows. Stops mid-word."""

from __future__ import annotations

import logging
import queue
import threading
from typing import Callable

log = logging.getLogger("takeoff.tts")
ASYNC, PURGE, NOT_XML = 1, 2, 16


class Speaker(threading.Thread):
    """`on_state(True|False)` reports when speech starts and ends."""

    def __init__(self, on_state: Callable[[bool], None]):
        super().__init__(name="tts", daemon=True)
        self.on_state = on_state
        self.text = ""  # what is being said, for the echo check
        self.speaking = False
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._cut = threading.Event()

    def say(self, text: str) -> None:
        if text.strip():
            self._queue.put(text.strip())

    def cut(self) -> None:
        """Stop now and forget anything waiting to be said."""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._cut.set()

    def close(self) -> None:
        self.cut()
        self._queue.put(None)

    def run(self) -> None:
        import comtypes
        import comtypes.client

        comtypes.CoInitializeEx(0)
        try:
            voice = comtypes.client.CreateObject("SAPI.SpVoice", dynamic=True)
            voice.Rate = 2
        except OSError as e:
            log.warning("no Windows voice: %s", e)
            return
        while (text := self._queue.get()) is not None:
            self._cut.clear()
            self.text, self.speaking = text, True
            self.on_state(True)
            try:
                voice.Speak(text, ASYNC | NOT_XML)
                while not voice.WaitUntilDone(15):
                    if self._cut.is_set():
                        voice.Speak("", ASYNC | PURGE)
                        break
            except (OSError, comtypes.COMError) as e:
                log.warning("speech failed: %s", e)
            if self._queue.empty():
                self.speaking = False
                self.on_state(False)
