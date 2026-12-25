"""The `takeoff` command."""

from __future__ import annotations

import argparse
import asyncio
import logging
import logging.handlers
import os
import sys
import threading

from . import __version__
from .config import HOME, PRESETS, Config, ConfigError


def _logging(console: bool, name: str) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(HOME / name, maxBytes=1_000_000, backupCount=1, encoding="utf-8")]
    if console and sys.stderr:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s.%(msecs)03d %(name)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpcore", "websockets", "faster_whisper", "comtypes"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _serve(cfg: Config, with_client: bool) -> int:
    from .brain.server import run_server

    _logging(not with_client, "takeoff.log")
    if with_client:
        def watch() -> None:
            sys.stdin.buffer.read()  # returns when the client goes away
            os._exit(0)

        threading.Thread(target=watch, daemon=True).start()
    try:
        asyncio.run(run_server(cfg))
    except KeyboardInterrupt:
        pass
    except OSError as e:
        logging.getLogger("takeoff").error("cannot listen on port %d: %s", cfg.port, e)
        return 1
    return 0


def _setup(cfg: Config) -> int:
    from .brain.stt import LocalWhisper

    print(f"Downloading the local speech model ({cfg.local_whisper}), used when cloud speech is unavailable...")
    LocalWhisper(cfg.local_whisper, cfg.language).load()
    print("Ready.")
    return 0


def _doctor(cfg: Config, online: bool) -> int:
    """Checks each thing Takeoff needs and says how to fix what is missing."""
    failures = 0

    def report(ok: bool, name: str, detail: str) -> None:
        nonlocal failures
        failures += not ok
        print(f"[{'ok' if ok else '!!'}] {name}: {detail}")

    report(sys.platform == "win32", "Windows", sys.platform)
    report(not cfg.missing_key, "Model", f"{cfg.provider}, {cfg.text_model} and {cfg.vision_model}"
           if not cfg.missing_key else f"set {cfg.missing_key} in .env (free key: {PRESETS[cfg.provider]['key_page']})")

    report(cfg.stt == "local" or bool(cfg.stt_key), "Speech",
           cfg.stt if cfg.stt == "local" or cfg.stt_key else f"no key for {cfg.stt}; using local Whisper")

    import sounddevice as sd

    from .config import RATE
    try:
        name = sd.query_devices(kind="input")["name"]
        with sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16") as mic:
            data = bytes(mic.read(RATE // 4)[0])
        silent = not any(data)
        report(not silent, "Microphone", name if not silent else
               f"{name} is silent. Turn on Settings > Privacy & security > Microphone > "
               "'Let desktop apps access your microphone'")
    except (sd.PortAudioError, ValueError) as e:
        report(False, "Microphone", f"{e}. Check Settings > Privacy & security > Microphone")

    from .client import win32
    win32.set_dpi_aware()
    import mss
    try:
        with mss.mss() as grabber:
            shot = grabber.grab(grabber.monitors[1])
        report(any(shot.bgra[::997]), "Screen", f"{shot.width}x{shot.height}")
    except mss.ScreenShotError as e:
        report(False, "Screen", str(e))

    def com_checks() -> tuple[int, int]:
        from .client.uia import Automation, comtypes

        controls = len(Automation().snapshot(win32.foreground()))
        return controls, comtypes.client.CreateObject("SAPI.SpVoice", dynamic=True).GetVoices().Count

    from concurrent.futures import ThreadPoolExecutor
    try:
        with ThreadPoolExecutor(1) as pool:  # COM work stays off this thread
            controls, voices = pool.submit(com_checks).result()
        report(True, "Controls", f"{controls} readable in the front window")
        report(voices > 0, "Voice", f"{voices} installed")
    except OSError as e:
        report(False, "Controls and voice", str(e))

    free = bool(win32.user32.RegisterHotKey(None, 9, 0x4002, 0x20))
    if free:
        win32.user32.UnregisterHotKey(None, 9)
    report(free, "Ctrl+Space", "free" if free else "used by another program (or Takeoff is already running)")

    if online and not cfg.missing_key and cfg.provider != "ollama":
        import httpx
        try:
            r = httpx.get(f"{cfg.base_url}/models", headers={"Authorization": f"Bearer {cfg.api_key}"}, timeout=10)
            r.raise_for_status()
            ids = {m["id"].removeprefix("models/") for m in r.json()["data"]}
            for model in dict.fromkeys((cfg.text_model, cfg.vision_model, cfg.backup_model, cfg.writer_model)):
                report(model in ids, model, "available" if model in ids else
                       f"not offered to your key; set TAKEOFF_TEXT_MODEL or TAKEOFF_VISION_MODEL. "
                       f"Available: {', '.join(sorted(ids)[:12])}")
        except (httpx.HTTPError, KeyError, ValueError) as e:
            status = getattr(getattr(e, "response", None), "status_code", "")
            report(False, "API", f"{type(e).__name__} {status}".strip())
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="takeoff", description="Voice-first desktop agent for Windows 11.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("run", help="start Takeoff (the default)")
    serve = commands.add_parser("serve", help="run only the brain")
    serve.add_argument("--with-client", action="store_true", help=argparse.SUPPRESS)
    commands.add_parser("client", help="run only the client, against a running brain")
    commands.add_parser("setup", help="download the local speech model")
    commands.add_parser("shortcut", help="add Takeoff to the desktop and Start menu")
    doctor = commands.add_parser("doctor", help="check permissions and configuration")
    doctor.add_argument("--online", action="store_true", help="also check the API key and models")
    args = parser.parse_args(argv)
    try:
        cfg = Config.load()
    except ConfigError as e:
        print(f"Configuration problem: {e}", file=sys.stderr)
        return 2
    if args.command == "serve":
        return _serve(cfg, args.with_client)
    if args.command == "setup":
        return _setup(cfg)
    if args.command == "doctor":
        return _doctor(cfg, args.online)
    if sys.platform != "win32":
        print("The Takeoff client needs Windows.", file=sys.stderr)
        return 1
    if args.command == "shortcut":
        from .client.shortcut import create

        for path in create():
            print(f"Added {path}")
        return 0
    from .client.app import run_client

    _logging(True, "client.log")
    return run_client(cfg, own_brain=args.command != "client")
