"""Speech to text: Gemini or Groq, with local faster-whisper when that fails."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import threading
import time
import wave
from dataclasses import dataclass

import httpx
import numpy as np
import webrtcvad

from ..config import RATE, Config

log = logging.getLogger("takeoff.stt")
GROQ_MODEL = "whisper-large-v3-turbo"
GEMINI_MODEL = "gemini-transcribe-1"
FRAME = RATE * 30 // 1000 * 2  # bytes in 30 ms
# What Whisper tends to write for noise.
_NOISE = re.compile(r"^\W*(?:thank you|thanks for watching|you|bye|\[.*\]|\(.*\))?\W*$", re.I)

NAME = "Takeoff"  # recognisers are told to expect it
# How the name comes out when it is misheard. Only at the start, where the user is
# calling it: "tika" alone is enough there, while words that mean something else
# ("take off", "tikka") also need a "hey" or a comma.
_MISHEARD = re.compile(
    r"^(?:(hey|hi|ok|okay)[,\s]+(?:t[ie]+[ck]+a|take[\s-]?off?|tick\s?off)\b|(?:t[ie]+ka\b|(?:tikka|tica|take[\s-]off|tick\s?off)(?=[,.])))",
    re.I)


def fix_name(text: str) -> str:
    return _MISHEARD.sub(lambda m: f"{m[1]} {NAME}" if m[1] else NAME, text, count=1)


@dataclass
class Transcript:
    text: str
    engine: str
    ms: int


def trim(pcm: bytes) -> bytes:
    """The part with speech, plus 200 ms either side; b'' when there is none."""
    vad = webrtcvad.Vad(2)
    frames = [pcm[i:i + FRAME] for i in range(0, len(pcm) - FRAME + 1, FRAME)]
    voiced = [i for i, f in enumerate(frames) if vad.is_speech(f, RATE)]
    if len(voiced) < 4:
        return b""
    return b"".join(frames[max(0, voiced[0] - 7):voiced[-1] + 8])


def to_wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return out.getvalue()


class LocalWhisper:
    def __init__(self, model: str, language: str):
        self.name, self.language = model, language
        self._model = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                try:  # no network round trip once the model is on disk
                    self._model = WhisperModel(self.name, device="cpu", compute_type="int8", local_files_only=True)
                except Exception:
                    log.info("downloading local speech model %s", self.name)
                    self._model = WhisperModel(self.name, device="cpu", compute_type="int8")
            return self._model

    def run(self, pcm: bytes) -> str:
        audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
        language = "en" if self.name.endswith(".en") else self.language
        segments, _ = self.load().transcribe(
            audio, language=language, beam_size=1, without_timestamps=True, condition_on_previous_text=False,
            hotwords=NAME)
        return " ".join(s.text.strip() for s in segments)


class STT:
    def __init__(self, cfg: Config, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.local = LocalWhisper(cfg.local_whisper, cfg.language)
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0), transport=transport,
                                      limits=httpx.Limits(keepalive_expiry=120))
        self._cloud_after = 0.0  # monotonic time before which the cloud is skipped

    @property
    def engine(self) -> str:
        cloud = self.cfg.stt_key and time.monotonic() >= self._cloud_after
        return self.cfg.stt if cloud else "local"

    async def close(self) -> None:
        await self.http.aclose()

    async def warm(self) -> None:
        if self.engine == "local":
            await asyncio.to_thread(self.local.load)

    async def transcribe(self, pcm: bytes) -> Transcript:
        t0 = time.perf_counter()
        engine = self.engine
        speech = trim(pcm)
        text = ""
        if speech:
            if engine != "local":
                try:
                    text = await (self._gemini(speech) if engine == "gemini" else self._groq(speech))
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
                    response = getattr(e, "response", None)
                    detail = f" {response.status_code} {response.text[:300]}" if response is not None else ""
                    log.warning("%s speech failed (%s%s); using local Whisper", engine, type(e).__name__, detail)
                    engine = "local"
            if engine == "local":
                text = await asyncio.to_thread(self.local.run, speech)
        text = fix_name(" ".join(text.split()))
        if _NOISE.match(text):
            text = ""
        return Transcript(text, engine, round((time.perf_counter() - t0) * 1000))

    async def _groq(self, pcm: bytes) -> str:
        r = await self.http.post(
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {self.cfg.stt_key}"},
            data={"model": GROQ_MODEL, "language": self.cfg.language, "response_format": "json", "temperature": "0",
                  "prompt": f"{NAME}, open YouTube."},
            files={"file": ("speech.wav", to_wav(pcm), "audio/wav")},
        )
        self._check(r)
        return str(r.json()["text"])

    async def _gemini(self, pcm: bytes) -> str:
        audio = base64.b64encode(to_wav(pcm)).decode()
        r = await self.http.post(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            headers={"x-goog-api-key": self.cfg.stt_key},
            json={
                "model": GEMINI_MODEL,
                "input": [{"type": "audio", "data": audio, "mime_type": "audio/wav"}],
                "generation_config": {"transcription_config": {"language_codes": [self.cfg.language],
                                                                 "custom_vocabulary": [NAME, "Anthropic"]}},
            },
        )
        self._check(r)
        data = r.json()
        if isinstance(data.get("output_text"), str):
            return data["output_text"]
        return " ".join(part["text"] for step in data["steps"] for part in step.get("content") or []
                        if isinstance(part.get("text"), str))

    def _check(self, r: httpx.Response) -> None:
        """Skip the cloud for a while after a limit or a refused key."""
        if r.status_code == 429:
            try:
                wait = float(r.headers.get("retry-after", 60))
            except ValueError:
                wait = 60.0
            self._cloud_after = time.monotonic() + wait
        elif r.status_code in (401, 403):
            self._cloud_after = time.monotonic() + 600
        r.raise_for_status()
