"""BR-F4 edge side: outbound tunnel client to the cloud brain.

Dials ``EDGE_CLOUD_URL`` ``/edge/tunnel`` with the ``EDGE_TOKEN`` issued by
``/v1/edge/register`` and executes frames against the local ASGI app —
the edge never opens an inbound port; the cloud reaches it only through
this authenticated channel.

Frame coverage: v1 ``request``/``response``/``ping`` plus the v2 stream
frames (D19 / tunnel-frame.v2): ``stream_open`` (kind ``sse`` → streamed
HTTP response chunks, kind ``websocket`` → bridged local WebSocket),
``stream_data``, ``stream_credit`` and ``stream_close``. Reconnects with
exponential backoff; one tunnel per process.

Started by ``server.startup`` on edge-capable profiles when both env vars
are set. ``httpx`` and ``websockets`` are imported lazily.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import random
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)

_PING_S = 20.0
_STREAM_WINDOW = int(os.getenv("EDGE_STREAM_WINDOW_BYTES", str(8 * 1024 * 1024)))
_STREAM_STALL_S = float(os.getenv("EDGE_STREAM_STALL_S", "30"))
_HOP_HEADERS = {"host", "content-length", "connection", "transfer-encoding",
                "upgrade", "cookie"}


def _b64d(s: str) -> bytes:
    return base64.b64decode(s or "")


def _b64e(b: bytes) -> str:
    return base64.b64encode(b).decode()


class EdgeTunnelClient:
    def __init__(self, app: Any):
        self.app = app
        self.cloud_url = (os.getenv("EDGE_CLOUD_URL") or "").rstrip("/")
        self.token = os.getenv("EDGE_TOKEN") or ""
        self.version = int(os.getenv("EDGE_TUNNEL_VERSION", "2"))
        self.local_http = os.getenv("EDGE_LOCAL_URL", "http://127.0.0.1:8080").rstrip("/")
        self._stop = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._streams: Dict[str, asyncio.Task] = {}
        self._inbound: Dict[str, asyncio.Queue] = {}
        self._credits: Dict[str, int] = {}
        self._credit_ready: Dict[str, asyncio.Event] = {}

    # -- lifecycle ---------------------------------------------------------

    async def run(self) -> None:
        import websockets

        url = (self.cloud_url.replace("https://", "wss://")
               .replace("http://", "ws://")
               + f"/edge/tunnel?token={self.token}&v={self.version}")
        backoff = 1.0
        while not self._stop.is_set():
            try:
                async with websockets.connect(url, max_size=8 * 1024 * 1024) as ws:
                    log.info("edge tunnel: connected to %s (v%d)",
                             self.cloud_url, self.version)
                    pinger = asyncio.create_task(self._pinger(ws))
                    try:
                        async for raw in ws:
                            await self._on_frame(ws, raw)
                    finally:
                        pinger.cancel()
                        for task in self._streams.values():
                            task.cancel()
                        self._streams.clear()
                        self._inbound.clear()
                    backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.info("edge tunnel: disconnected (%s); retry in %.1fs",
                         exc, backoff)
            try:
                await asyncio.wait_for(
                    self._stop.wait(), backoff + random.uniform(0, backoff / 2))
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, 30)

    def stop(self) -> None:
        self._stop.set()

    async def _pinger(self, ws) -> None:
        while True:
            await asyncio.sleep(_PING_S)
            await self._send(ws, {"type": "ping"})

    async def _send(self, ws, frame: Dict[str, Any]) -> None:
        async with self._send_lock:
            await ws.send(json.dumps(frame))

    # -- inbound dispatch ----------------------------------------------------

    async def _on_frame(self, ws, raw: str) -> None:
        try:
            frame = json.loads(raw)
        except ValueError:
            return
        ftype = frame.get("type")
        sid = frame.get("sid")
        if "id" in frame and "method" in frame:
            asyncio.create_task(self._handle_request(ws, frame))
        elif ftype == "stream_open" and sid:
            self._credits[sid] = _STREAM_WINDOW
            task = asyncio.create_task(self._open_stream(ws, frame))
            self._streams[sid] = task
        elif ftype == "stream_credit" and sid:
            self._credits[sid] = self._credits.get(sid, 0) + int(frame.get("bytes") or 0)
            ev = self._credit_ready.get(sid)
            if ev:
                ev.set()
        elif sid and sid in self._inbound:
            await self._inbound[sid].put(frame)
        elif ftype == "ping":
            await self._send(ws, {"type": "pong"})

    # -- v1 request/response -------------------------------------------------

    async def _handle_request(self, ws, frame: Dict[str, Any]) -> None:
        try:
            status, headers, body = await self._exec_http(
                frame["method"], frame["path"],
                frame.get("headers") or {}, frame.get("body_b64"))
        except Exception as exc:
            log.info("edge tunnel: local request %s %s failed: %s",
                     frame.get("method"), frame.get("path"), exc)
            status, headers, body = 502, {}, b""
        await self._send(ws, {"id": frame["id"], "status": status,
                              "headers": headers, "body_b64": _b64e(body)})

    async def _exec_http(self, method: str, path: str,
                         headers: Dict[str, str], body_b64: Optional[str]):
        import httpx
        transport = httpx.ASGITransport(app=self.app)
        clean = {k: v for k, v in headers.items() if k.lower() not in _HOP_HEADERS}
        async with httpx.AsyncClient(transport=transport,
                                     base_url=self.local_http,
                                     timeout=60) as c:
            r = await c.request(method, path, headers=clean,
                                content=_b64d(body_b64 or ""))
            return r.status_code, dict(r.headers), r.content

    # -- v2 streams ------------------------------------------------------------

    async def _spend_credit(self, sid: str, nbytes: int) -> bool:
        while self._credits.get(sid, 0) < nbytes:
            ev = self._credit_ready.setdefault(sid, asyncio.Event())
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), _STREAM_STALL_S)
            except asyncio.TimeoutError:
                log.info("edge tunnel: stream %s stalled on credit", sid)
                return False
        self._credits[sid] -= nbytes
        return True

    async def _open_stream(self, ws, frame: Dict[str, Any]) -> None:
        if frame.get("kind") == "websocket":
            await self._bridge_websocket(ws, frame)
        else:
            await self._stream_http(ws, frame)

    async def _stream_http(self, ws, frame: Dict[str, Any]) -> None:
        sid = frame["sid"]
        seq = 0
        try:
            import httpx
            transport = httpx.ASGITransport(app=self.app)
            clean = {k: v for k, v in (frame.get("headers") or {}).items()
                     if k.lower() not in _HOP_HEADERS}
            async with httpx.AsyncClient(transport=transport,
                                         base_url=self.local_http,
                                         timeout=None) as c:
                req = c.build_request(frame.get("method") or "GET",
                                      frame["path"], headers=clean,
                                      content=_b64d(frame.get("body_b64")))
                async with c.send(req, stream=True) as r:
                    await self._send(ws, {"type": "stream_accept", "sid": sid,
                                          "status": r.status_code,
                                          "headers": dict(r.headers)})
                    async for chunk in r.aiter_bytes(64 * 1024):
                        if not await self._spend_credit(sid, len(chunk)):
                            break
                        await self._send(ws, {"type": "stream_data", "sid": sid,
                                              "seq": seq, "data_b64": _b64e(chunk)})
                        seq += 1
            await self._send(ws, {"type": "stream_close", "sid": sid, "code": 1000})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            try:
                await self._send(ws, {"type": "stream_close", "sid": sid,
                                      "reason": str(exc)[:200]})
            except Exception:
                pass
        finally:
            self._cleanup(sid)

    async def _bridge_websocket(self, ws, frame: Dict[str, Any]) -> None:
        import websockets
        sid = frame["sid"]
        local = (self.local_http.replace("https://", "wss://")
                 .replace("http://", "ws://") + frame["path"])
        inbound: asyncio.Queue = asyncio.Queue()
        self._inbound[sid] = inbound
        seq = 0
        try:
            async with websockets.connect(local, max_size=8 * 1024 * 1024) as lws:
                await self._send(ws, {"type": "stream_accept", "sid": sid,
                                      "status": 101, "headers": {}})

                async def to_local() -> None:
                    while True:
                        f = await inbound.get()
                        if f.get("type") != "stream_data":
                            await lws.close(code=int(f.get("code") or 1000))
                            return
                        data = _b64d(f.get("data_b64"))
                        if f.get("opcode") == "binary":
                            await lws.send(data)
                        else:
                            await lws.send(data.decode("utf-8", "replace"))

                async def from_local() -> None:
                    nonlocal seq
                    async for msg in lws:
                        payload = msg if isinstance(msg, (bytes, bytearray)) else msg.encode()
                        opcode = "binary" if isinstance(msg, (bytes, bytearray)) else "text"
                        if not await self._spend_credit(sid, len(payload)):
                            return
                        await self._send(ws, {"type": "stream_data", "sid": sid,
                                              "seq": seq, "opcode": opcode,
                                              "data_b64": _b64e(payload)})
                        seq += 1

                done, pending = await asyncio.wait(
                    {asyncio.create_task(to_local()),
                     asyncio.create_task(from_local())},
                    return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
                for t in done:
                    if t.exception():
                        raise t.exception()
                await self._send(ws, {"type": "stream_close", "sid": sid, "code": 1000})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            try:
                await self._send(ws, {"type": "stream_close", "sid": sid,
                                      "reason": str(exc)[:200]})
            except Exception:
                pass
        finally:
            self._cleanup(sid)

    def _cleanup(self, sid: str) -> None:
        self._streams.pop(sid, None)
        self._inbound.pop(sid, None)
        self._credits.pop(sid, None)
        self._credit_ready.pop(sid, None)


def start(app: Any) -> "tuple[EdgeTunnelClient, asyncio.Task] | None":
    """Create the client task when EDGE_CLOUD_URL + EDGE_TOKEN are configured."""
    if not (os.getenv("EDGE_CLOUD_URL") and os.getenv("EDGE_TOKEN")):
        return None
    client = EdgeTunnelClient(app)
    return client, asyncio.create_task(client.run())
