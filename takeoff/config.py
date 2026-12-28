"""Configuration from .env files and the environment, plus saved UI settings."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

HOME = Path.home() / ".takeoff"
SETTINGS = HOME / "settings.json"
MODES = ("dry-run", "background", "drive")
RATE = 16_000  # microphone sample rate used everywhere

PRESETS = {
    "groq": {
        "url": "https://api.groq.com/openai/v1",
        "text": "openai/gpt-oss-120b",
        "vision": "qwen/qwen3.8-27b",
        "backup": "qwen/qwen3.8-27b",
        "writer": "openai/gpt-oss-120b",
        "decider": "openai/gpt-oss-20b",
        "key": "GROQ_API_KEY",
        "stt": "groq",
        "key_page": "https://console.groq.com/keys",
    },
    "gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "text": "gemini-3.5-flash-lite",
        "vision": "gemini-3.5-flash-lite",
        "backup": "gemini-3.8-flash",
        "writer": "gemini-3.8-flash",
        "decider": "gemini-3.5-flash-lite",
        "key": "GEMINI_API_KEY",
        "stt": "gemini",
        "key_page": "https://aistudio.google.com/apikey",
    },
    "ollama": {
        "url": "http://127.0.0.1:11434",
        "text": "llama3.2",
        "vision": "llama3.2-vision",
        "backup": "",
        "writer": "llama3.2",
        "decider": "llama3.2",
        "key": "",
        "stt": "local",
        "key_page": "",
    },
}


class ConfigError(ValueError):
    """The configuration cannot work; the message says how to fix it."""


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = (os.environ.get(name) or default).strip().lower()
    if value not in allowed:
        raise ConfigError(f"{name}={value!r} is not one of: {', '.join(allowed)}")
    return value


def _number(name: str, default: int, low: int, high: int) -> int:
    raw = (os.environ.get(name) or str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name}={raw!r} is not a whole number") from None
    if not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}")
    return value


@dataclass
class Config:
    provider: str
    base_url: str
    api_key: str = field(repr=False)
    key_name: str
    stt_key: str = field(repr=False)
    text_model: str
    vision_model: str
    decider_model: str
    backup_model: str
    writer_model: str
    stt: str
    local_whisper: str
    language: str
    vision: str
    decider: str
    port: int
    max_turns: int

    @classmethod
    def load(cls) -> "Config":
        # Values already in the environment win, then ./.env, then ~/.takeoff/.env.
        load_dotenv(Path.cwd() / ".env")
        load_dotenv(HOME / ".env")
        provider = _choice("TAKEOFF_PROVIDER", "gemini", tuple(PRESETS))
        preset = PRESETS[provider]
        url = preset["url"]
        if provider == "ollama":
            url = os.environ.get("TAKEOFF_OLLAMA_URL") or url
        stt = _choice("TAKEOFF_STT", preset["stt"], ("gemini", "groq", "local"))
        return cls(
            provider=provider,
            base_url=url.rstrip("/"),
            api_key=os.environ.get(preset["key"], "").strip() if preset["key"] else "",
            key_name=preset["key"],
            stt_key=os.environ.get(PRESETS[stt]["key"], "").strip() if stt != "local" else "",
            text_model=os.environ.get("TAKEOFF_TEXT_MODEL") or preset["text"],
            vision_model=os.environ.get("TAKEOFF_VISION_MODEL") or preset["vision"],
            decider_model=os.environ.get("TAKEOFF_DECIDER_MODEL") or preset["decider"],
            backup_model=os.environ.get("TAKEOFF_BACKUP_MODEL") or preset["backup"],
            writer_model=os.environ.get("TAKEOFF_WRITER_MODEL") or preset["writer"],
            stt=stt,
            local_whisper=os.environ.get("TAKEOFF_LOCAL_WHISPER") or "base.en",
            language=os.environ.get("TAKEOFF_LANGUAGE") or "en",
            vision=_choice("TAKEOFF_VISION", "auto", ("auto", "always", "never")),
            decider=_choice("TAKEOFF_DECIDER", "local", ("local", "model")),
            port=_number("TAKEOFF_PORT", 8765, 1024, 65535),
            max_turns=_number("TAKEOFF_MAX_TURNS", 40, 1, 80),
        )

    @property
    def missing_key(self) -> str:
        """Name of the key the planner needs and does not have, or ''."""
        return self.key_name if self.key_name and not self.api_key else ""


def load_token() -> str:
    """The secret a client must present. Stops web pages and other users'
    programs from driving the brain through the loopback port."""
    env = os.environ.get("TAKEOFF_TOKEN")
    if env:
        return env
    HOME.mkdir(parents=True, exist_ok=True)
    path = HOME / "token"
    if path.exists():
        token = path.read_text("utf-8").strip()
        if len(token) >= 32:
            return token
    token = secrets.token_urlsafe(32)
    path.write_text(token, "utf-8")
    return token


def load_settings() -> dict:
    settings = {"mode": "dry-run", "drive_ok": False, "speak": True, "voice": "Aoede", "history": True}
    try:
        saved = json.loads(SETTINGS.read_text("utf-8"))
        if isinstance(saved, dict):
            settings.update({k: saved[k] for k in settings if k in saved})
    except (OSError, ValueError):
        pass
    if settings["mode"] not in MODES or (settings["mode"] == "drive" and settings["drive_ok"] is not True):
        settings["mode"] = "dry-run"
    return settings


def save_settings(settings: dict) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, indent=2), "utf-8")
    tmp.replace(SETTINGS)
