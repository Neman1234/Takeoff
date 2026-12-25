"""Speech output: a natural voice (see voice.py), or the one built into Windows
when that cannot be reached. Stops mid-word."""

from __future__ import annotations

import logging
import queue
import re
import threading
from typing import Callable

from .voice import RATE, LiveVoice, VoiceError

log = logging.getLogger("takeoff.tts")
ASYNC, PURGE, NOT_XML = 1, 2, 16
IDLE_S = 120  # close an unused connection after this

_UNITS = (("°F", " degrees"), ("°C", " degrees Celsius"), (" mph", " miles per hour"), (" km/h", " kilometers per hour"))


class Unheard(RuntimeError):
    """The natural voice failed before it made a sound."""


def speakable(text: str) -> str:
    """The text as a person would read it out."""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://(?:www\.)?([^\s/]+)\S*", r"\1", text)
    text = re.sub(r"(\d(?:[\d,.]*\d)?) USD\b", r"$\1", text)
    text = re.sub(r"(?<!\w)[*_`#]+(?=\w)|(?<=\w)[*`]+", "", text)
    for sign, words in _UNITS:
        text = text.replace(sign, words)
    return " ".join(text.split())


class Speaker(threading.Thread):
    """`on_state(True|False)` reports when speech starts and ends."""

    def __init__(self, on_state: Callable[[bool], None], voice: LiveVoice | None = None):
        super().__init__(name="tts", daemon=True)
        self.on_state, self.voice = on_state, voice
        self.text = ""  # what is being said, for the echo check
        self.speaking = False
        self._queue: queue.Queue[str | Callable | None] = queue.Queue()
        self._cut = threading.Event()
        self._sapi = None

    def say(self, text: str) -> None:
        if text := speakable(text):
            self._queue.put(text)

    def prepare(self) -> None:
        """Connect now, so that the reply starts without a wait."""
        if self.voice and self.voice.ready:
            self._queue.put(self.voice.open)

    def choose(self, name: str) -> None:
        if self.voice:
            self._queue.put(lambda: self.voice.choose(name))

    def cut(self) -> None:
        """Stop now and forget anything waiting to be said."""
        waiting = []
        while True:
            try:
                waiting.append(self._queue.get_nowait())
            except queue.Empty:
                break
        for item in waiting:
            if callable(item):
                self._queue.put(item)
        self._cut.set()

    def close(self) -> None:
        self.cut()
        self._queue.put(None)

    def run(self) -> None:
        import comtypes

        comtypes.CoInitializeEx(0)
        while True:
            try:
                item = self._queue.get(timeout=IDLE_S)
            except queue.Empty:
                if self.voice:
                    self.voice.drop()
                continue
            if item is None:
                break
            try:
                if callable(item):
                    item()
                else:
                    self._cut.clear()
                    self.text, self.speaking = item, True
                    self._speak(item)
            except Exception as e:  # never lose the thread: later replies still count
                log.warning("speech failed: %s: %s", type(e).__name__, e)
            if self.speaking and self._queue.empty():
                self.speaking = False
                self.on_state(False)
        if self.voice:
            self.voice.drop()

    def _speak(self, text: str) -> None:
        if self.voice and self.voice.ready:
            try:
                return self._play(text)
            except Unheard as e:
                log.warning("using the Windows voice: %s", e)
        self._windows(text)

    def _play(self, text: str) -> None:
        import sounddevice as sd

        step = RATE // 25 * 2  # 40 ms: how soon a cut is heard
        written, told = 0, False
        try:
            with sd.RawOutputStream(samplerate=RATE, channels=1, dtype="int16", latency=0.2) as out:
                for sound in self.voice.stream(text, self._cut):
                    for at in range(0, len(sound), step):
                        if self._cut.is_set():
                            break
                        out.write(sound[at:at + step])
                        written += step
                        # The microphone learns how loud Takeoff is from its first
                        # moments, so report only once it can really be heard.
                        if not told and written >= 7 * step:
                            told = True
                            self.on_state(True)
                if self._cut.is_set():
                    out.abort()
                else:
                    out.stop()  # after what is buffered has been heard
        except (VoiceError, sd.PortAudioError) as e:
            if not written:
                raise Unheard(f"{type(e).__name__}: {e}") from None
            log.warning("the voice broke off: %s", e)

    def _windows(self, text: str) -> None:
        import comtypes.client

        if self._cut.is_set():
            return
        if self._sapi is None:
            self._sapi = comtypes.client.CreateObject("SAPI.SpVoice", dynamic=True)
            self._sapi.Rate = 1
        self.on_state(True)
        self._sapi.Speak(text, ASYNC | NOT_XML)
        while not self._sapi.WaitUntilDone(15):
            if self._cut.is_set():
                self._sapi.Speak("", ASYNC | PURGE)
                return
