"""Past requests, kept in one file on this PC. Typed text is never stored, only
how much of it there was."""

from __future__ import annotations

import json
import logging
import time
import uuid

from .. import config

log = logging.getLogger("takeoff.history")
KEEP = 500
STEPS = 60  # per request


class History:
    """Newest first. Used from the Qt thread only."""

    def __init__(self):
        self.path = config.HOME / "history.json"
        self.entries: list[dict] = []
        try:
            saved = json.loads(self.path.read_text("utf-8"))
            self.entries = [self._clean(e) for e in saved if isinstance(e, dict) and e.get("id") and e.get("text")]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as e:
            log.warning("could not read the history: %s", e)
            try:  # keep it aside instead of writing over it
                self.path.replace(self.path.with_suffix(".unreadable.json"))
            except OSError:
                pass

    @staticmethod
    def _clean(e: dict) -> dict:
        status = str(e.get("status", "stopped"))
        steps = [{"text": str(s.get("text", "")), "ok": bool(s.get("ok")), "verb": str(s.get("verb", "")),
                  "count": int(s.get("count", 1))} for s in e.get("steps", []) if isinstance(s, dict)]
        return {"id": str(e["id"]), "at": float(e.get("at", 0)), "text": str(e["text"]),
                "result": str(e.get("result", "")), "steps": steps,
                # Takeoff was closed in the middle of it.
                "status": "stopped" if status == "running" else status}

    def begin(self, text: str) -> dict:
        entry = {"id": uuid.uuid4().hex, "at": time.time(), "text": text, "result": "", "steps": [],
                 "status": "running"}
        self.entries.insert(0, entry)
        del self.entries[KEEP:]
        self.save()
        return entry

    def step(self, entry: dict, verb: str, text: str, ok: bool) -> None:
        if verb == "say":
            entry["result"] = text
            return
        steps = entry["steps"]
        last = steps[-1] if steps else None
        if last and last["verb"] == verb == "press" and last["ok"] and ok:  # a game is one line, not hundreds
            last["count"] += 1
            last["text"] = f"Pressed keys {last['count']} times"
        elif len(steps) < STEPS:
            steps.append({"text": text, "ok": ok, "verb": verb, "count": 1})

    def end(self, entry: dict, result: str, status: str) -> None:
        entry["status"] = status
        entry["result"] = result or entry["result"]
        self.save()

    def delete(self, entry_id: str) -> None:
        self.entries = [e for e in self.entries if e["id"] != entry_id]
        self.save()

    def clear(self) -> None:
        self.entries = []
        self.save()

    def save(self) -> None:
        try:
            config.HOME.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.entries, ensure_ascii=False), "utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("could not save the history: %s", e)
