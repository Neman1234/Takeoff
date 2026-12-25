"""`takeoff serve`: one WebSocket session per client, on loopback only."""

from __future__ import annotations

import asyncio
import hmac
import logging

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from .. import protocol
from ..config import RATE, Config, load_token
from .planner import Planner, TaskFailed
from .providers import Provider, ProviderError
from .stt import STT

log = logging.getLogger("takeoff.brain")
HOST = "127.0.0.1"
MAX_AUDIO = RATE * 2 * 60  # one minute


class Session:
    def __init__(self, ws: ServerConnection, cfg: Config, provider: Provider, stt: STT):
        self.ws, self.cfg, self.provider, self.stt = ws, cfg, provider, stt
        self.frame: bytes | None = None
        self.audio = bytearray()
        self.recording = False
        self.planner: Planner | None = None
        self.job: asyncio.Task | None = None
        self.past: list[tuple[str, str]] = []
        self.document = None  # the last one written
        self.background: set[asyncio.Task] = set()

    async def send(self, kind: str, **data) -> None:
        await self.ws.send(protocol.pack(kind, **data))

    def spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.background.add(task)
        task.add_done_callback(self._reap)

    def _reap(self, task: asyncio.Task) -> None:
        self.background.discard(task)
        if not task.cancelled() and (e := task.exception()) and not isinstance(e, ConnectionClosed):
            log.error("background job failed", exc_info=e)

    async def run(self) -> None:
        await self.send("ready", provider=self.cfg.provider, model=self.cfg.text_model,
                        vision=self.cfg.vision_model, stt=self.stt.engine, missing_key=self.cfg.missing_key)
        self.spawn(self.stt.warm())
        try:
            async for message in self.ws:
                if isinstance(message, bytes):
                    self.on_binary(message)
                else:
                    await self.on_message(protocol.unpack(message))
        finally:
            self.cancel()
            for task in list(self.background):
                task.cancel()

    def on_binary(self, message: bytes) -> None:
        kind, body = message[:1], message[1:]
        if kind == protocol.FRAME:
            self.frame = body
        elif kind == protocol.AUDIO and self.recording and len(self.audio) < MAX_AUDIO:
            self.audio += body

    async def on_message(self, m: dict) -> None:
        kind = m["type"]
        if kind == "ack" and self.planner and m.get("task") == self.planner.id:
            self.planner.on_ack(int(m["turn"]), int(m["id"]), bool(m["ok"]), str(m.get("msg", "")),
                                str(m.get("data", "")))
        elif kind == "context" and self.planner and m.get("task") == self.planner.id:
            self.planner.on_context(m["context"])
        elif kind == "audio.start":
            self.audio.clear()
            self.recording = True
            self.spawn(self.provider.warm())
        elif kind == "audio.end":
            self.recording = False
            pcm = bytes(self.audio)
            self.audio.clear()
            self.spawn(self.transcribe(pcm))
        elif kind == "audio.cancel":
            self.recording = False
            self.audio.clear()
        elif kind == "task":
            self.cancel()
            self.job = asyncio.create_task(self.plan(m))
        elif kind == "cancel":
            self.cancel()

    def cancel(self) -> None:
        if self.job and not self.job.done():
            self.job.cancel()
        self.job = self.planner = None

    async def transcribe(self, pcm: bytes) -> None:
        try:
            t = await self.stt.transcribe(pcm)
            await self.send("transcript", text=t.text, ms=t.ms, engine=t.engine, error="")
        except ConnectionClosed:
            raise
        except Exception as e:
            log.exception("speech to text failed")
            await self.send("transcript", text="", ms=0, engine="", error=f"Speech to text failed: {type(e).__name__}")

    async def plan(self, m: dict) -> None:
        task_id, text = str(m["task"]), str(m["text"])[:2000]
        if self.cfg.missing_key:
            await self.send("error", task=task_id, message=f"Add {self.cfg.missing_key} to .env, then restart Takeoff.")
            return
        self.planner = planner = Planner(self.cfg, self.provider, self.send, lambda: self.frame,
                                         task_id, text, str(m.get("mode", "dry-run")), list(self.past), self.document)
        try:
            summary = await planner.run(m.get("context") or {})
            self.past.append((text, summary or "done"))
            await self.send("done", task=task_id, summary=summary)
        except asyncio.CancelledError:
            self.past.append((text, "stopped by the user; last step: " + (planner.steps or ["none"])[-1]))
            raise
        except ConnectionClosed:
            pass
        except TimeoutError:
            await self.send("error", task=task_id, message="The screen did not report back in time.")
        except (TaskFailed, ProviderError) as e:
            self.past.append((text, f"failed: {e}"))
            await self.send("error", task=task_id, message=str(e))
        except Exception as e:
            log.exception("planner failed")
            await self.send("error", task=task_id, message=f"Internal error: {type(e).__name__}. See ~/.takeoff/takeoff.log")
        finally:
            del self.past[:-3]
            self.document = planner.last
            if self.planner is planner:
                self.planner = None


async def run_server(cfg: Config, ready: asyncio.Event | None = None,
                     provider: Provider | None = None, stt: STT | None = None) -> None:
    token = load_token()
    provider = provider or Provider(cfg)
    stt = stt or STT(cfg)

    async def handler(ws: ServerConnection) -> None:
        try:
            async with asyncio.timeout(5):
                hello = protocol.unpack(await ws.recv())
            given = str(hello.get("token", ""))
            if hello["type"] != "hello" or not hmac.compare_digest(given.encode(), token.encode()):
                await ws.close(1008, "bad token")
                return
        except (TimeoutError, ValueError, TypeError):
            await ws.close(1008, "expected hello")
            return
        except ConnectionClosed:
            return
        session = Session(ws, cfg, provider, stt)
        try:
            await session.run()
        except ConnectionClosed:
            pass
        except (ValueError, KeyError, TypeError) as e:
            log.warning("bad message: %s", type(e).__name__)
            await ws.close(1007, "bad message")

    # origins=[None]: browsers always send Origin, so web pages are refused.
    async with serve(handler, HOST, cfg.port, origins=[None], max_size=protocol.MAX_MESSAGE,
                     compression=None, ping_interval=20):
        log.info("brain listening on ws://%s:%d (%s)", HOST, cfg.port, cfg.provider)
        if ready:
            ready.set()
        try:
            await asyncio.Future()
        finally:
            await provider.close()
            await stt.close()
