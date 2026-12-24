"""Microphone. Open only while the talk keys are held, or while Takeoff speaks
so that you can talk over it."""

from __future__ import annotations

import logging
import math
import threading
from collections import deque
from typing import Callable

import numpy as np
import sounddevice as sd
import webrtcvad

from ..config import RATE

log = logging.getLogger("takeoff.audio")
BLOCK = RATE * 30 // 1000  # 30 ms
PRE_ROLL = 14  # blocks kept from before a barge-in was recognised
CALIBRATE = 12  # blocks used to learn how loud the speakers are in the mic
ABOVE_ECHO_DB = 9.0
START_BLOCKS = 6  # 180 ms of voice in a row (one gap allowed)
END_BLOCKS = 23  # 700 ms of quiet ends a hands-free utterance


def level(block: bytes) -> float:
    data = np.frombuffer(block, np.int16).astype(np.float32)
    rms = math.sqrt(float(np.mean(data * data))) if len(data) else 0.0
    return 20 * math.log10(max(rms, 1.0) / 32768.0)


class BargeIn:
    """Finds the user's voice over Takeoff's own. There is no echo canceller, so
    the first blocks measure the echo and the user must be clearly louder."""

    def __init__(self):
        self.vad = webrtcvad.Vad(3)
        self.recent: deque[bytes] = deque(maxlen=PRE_ROLL)
        self.echo: float = -60.0
        self.seen = self.voiced = self.gaps = self.quiet = 0
        self.talking = False

    def feed(self, block: bytes) -> str:
        """'' | 'start' | 'talking' | 'end'"""
        db = level(block)
        speech = self.vad.is_speech(block, RATE)
        if self.talking:
            self.quiet = 0 if speech and db > self.start_db - 14 else self.quiet + 1
            return "end" if self.quiet >= END_BLOCKS else "talking"
        self.recent.append(block)
        self.seen += 1
        if self.seen <= CALIBRATE:
            self.echo = max(self.echo, db)
            return ""
        if speech and db > max(self.echo + ABOVE_ECHO_DB, -45.0):
            self.voiced += 1
        else:
            self.gaps += 1
            # Follow slow changes in how loud the reply is.
            self.echo = max(self.echo - 0.05, min(db, self.echo + 0.5))
            if self.gaps > 1:
                self.voiced = self.gaps = 0
        if self.voiced >= START_BLOCKS:
            self.talking, self.start_db = True, db
            return "start"
        return ""


class Mic:
    """`on_audio(bytes)` and `on_event('barge' | 'end')` run on the audio thread."""

    def __init__(self, on_audio: Callable[[bytes], None], on_event: Callable[[str], None]):
        self.on_audio, self.on_event = on_audio, on_event
        self.mode = "off"  # off | talk | listen (for a barge-in)
        self._barge: BargeIn | None = None
        self._stream: sd.RawInputStream | None = None
        self._lock = threading.Lock()

    def _callback(self, data, _frames, _time, _status) -> None:
        block = bytes(data)
        if self.mode == "talk":
            self.on_audio(block)
        elif self.mode == "listen" and (barge := self._barge):
            event = barge.feed(block)
            if event == "start":
                self.on_event("barge")
                for old in barge.recent:
                    self.on_audio(old)
            elif event == "talking":
                self.on_audio(block)
            elif event == "end":
                self.mode = "ending"
                self.on_event("end")

    def _start(self) -> None:
        if self._stream is None:
            self._stream = sd.RawInputStream(samplerate=RATE, blocksize=BLOCK, channels=1, dtype="int16",
                                             latency="low", callback=self._callback)
        if not self._stream.active:
            self._stream.start()

    def _open(self, mode: str) -> None:
        with self._lock:
            self.mode = mode
            try:
                self._start()
            except sd.PortAudioError:
                # The device went away or changed: rescan once.
                self._drop()
                sd._terminate()
                sd._initialize()
                try:
                    self._start()
                except sd.PortAudioError:
                    self._drop()
                    self.mode = "off"
                    raise

    def _drop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            except sd.PortAudioError:
                pass
            self._stream = None

    def prepare(self) -> None:
        """Create the stream without starting it, so the first press is fast."""
        with self._lock:
            try:
                if self._stream is None:
                    self._stream = sd.RawInputStream(samplerate=RATE, blocksize=BLOCK, channels=1, dtype="int16",
                                                     latency="low", callback=self._callback)
            except sd.PortAudioError as e:
                log.warning("no microphone: %s", e)

    def talk(self) -> None:
        self._open("talk")

    def listen(self) -> None:
        self._barge = BargeIn()
        self._open("listen")

    @property
    def barging(self) -> bool:
        return self.mode == "listen" and self._barge is not None and self._barge.talking

    def off(self) -> None:
        with self._lock:
            self.mode = "off"
            if self._stream is not None and self._stream.active:
                try:
                    self._stream.stop()
                except sd.PortAudioError:
                    self._drop()

    def close(self) -> None:
        self.off()
        with self._lock:
            self._drop()
