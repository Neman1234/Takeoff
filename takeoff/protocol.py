"""The wire between client and brain: JSON text messages plus tagged binary.

client -> brain
  hello {token}                    first message; anything else closes the socket
  audio.start {}                   then AUDIO binary chunks (16 kHz mono s16le)
  audio.end {}                     transcribe what was sent
  audio.cancel {}                  drop it
  task {task, text, mode, context} start planning (replaces a running task)
  context {task, context}          answer to `observe`
  ack {task, turn, id, ok, msg, data} result of one command; data is what a connector found
  cancel {}                        stop planning now
  FRAME binary                     newest changed screen frame (JPEG)

brain -> client
  ready {provider, model, stt, missing_key}
  transcript {text, ms, engine, error}
  cmd {task, turn, id, line, risk} one command, sent as soon as its line is complete;
                                   `document` also carries doc {title, style, accent, body}
  observe {task, turn, frame}      wait for the screen to settle, then send context
  status {text}                    e.g. waiting for a rate limit
  done {task, summary} | error {task, message}
"""

from __future__ import annotations

import json

FRAME = b"\x01"
AUDIO = b"\x02"
MAX_MESSAGE = 8 * 1024 * 1024
PATH = "/v1/session"


def pack(kind: str, **data) -> str:
    return json.dumps({"type": kind, **data}, ensure_ascii=False, separators=(",", ":"))


def unpack(raw: str) -> dict:
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise ValueError("message has no type")
    return data
