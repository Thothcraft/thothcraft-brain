"""Owner-scoped WebRTC signaling for the consented graphical-session host.

No video or clipboard is retained; SDP and the last optional agent screenshot
are bounded, in-memory leases. A single viewer owns remote input at a time.
"""
from __future__ import annotations

import secrets
import os
import json
import time
from dataclasses import dataclass, field
from threading import RLock
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, ConfigDict

from server.auth import get_current_user

router = APIRouter(prefix="/v1/edge/remote-desktop", tags=["remote-desktop"])
LEASE = 25.0
MAX_FRAME = 2 * 1024 * 1024


class Description(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["offer", "answer"]
    sdp: str = Field(min_length=1, max_length=65536)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["move", "button", "key", "wheel"]
    x: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    y: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    code: int | None = Field(default=None, ge=0, le=767)
    down: bool | None = None
    dx: int = Field(default=0, ge=-20, le=20)
    dy: int = Field(default=0, ge=-20, le=20)


class HostConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    control: bool = False
    agent: bool = False


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class Answer(Description):
    session_id: str = Field(min_length=16, max_length=128)


@dataclass
class Viewer:
    id: str
    offer: dict
    expires: float
    answer: dict | None = None
    controlling: bool = False
    control_epoch: int = 0


@dataclass
class Host:
    secret: str
    expires: float
    control: bool
    agent: bool
    viewer: Viewer | None = None
    frame: bytes | None = None
    frame_time: float = 0
    commands: list[dict] = field(default_factory=list)
    authority: int = 0


class Broker:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.hosts: dict[int, Host] = {}
        self.lock = RLock()

    def host(self, owner: int) -> Host | None:
        host = self.hosts.get(owner)
        if host is None or host.expires <= self.clock():
            self.hosts.pop(owner, None)
            return None
        if host.viewer and host.viewer.expires <= self.clock():
            if host.viewer.controlling:
                host.authority += 1
            host.viewer = None
        return host

    def verified(self, owner: int, secret: str) -> Host:
        host = self.host(owner)
        if not host or not secrets.compare_digest(host.secret, secret):
            raise HTTPException(403, "Desktop host lease expired")
        host.expires = self.clock() + LEASE
        return host

    def require(self, owner: int) -> Host:
        host = self.host(owner)
        if not host:
            raise HTTPException(409, "Start the desktop host in the Ubuntu graphical session")
        return host

    def viewer(self, owner: int, sid: str) -> Viewer:
        viewer = self.require(owner).viewer
        if not viewer or not secrets.compare_digest(viewer.id, sid):
            raise HTTPException(404, "Desktop session expired")
        viewer.expires = self.clock() + LEASE
        return viewer

    def register(self, owner: int, config: HostConfig) -> dict:
        with self.lock:
            if self.host(owner):
                raise HTTPException(409, "A desktop host is already online")
            secret = secrets.token_urlsafe(32)
            self.hosts[owner] = Host(secret, self.clock() + LEASE, config.control, config.agent)
            return {"host_token": secret}

    def status(self, owner: int) -> dict:
        with self.lock:
            host = self.host(owner)
            return {"online": bool(host), "busy": bool(host and host.viewer),
                    "control": bool(host and host.control), "agent": bool(host and host.agent)}

    def connect(self, owner: int, offer: Description) -> dict:
        if offer.type != "offer":
            raise HTTPException(422, "Expected offer")
        with self.lock:
            host = self.require(owner)
            if host.viewer:
                raise HTTPException(409, "Another viewer is connected")
            sid = secrets.token_urlsafe(24)
            host.viewer = Viewer(sid, offer.model_dump(), self.clock() + LEASE)
            return {"id": sid, "control": host.control}

    def poll(self, owner: int, secret: str) -> dict:
        with self.lock:
            host = self.verified(owner, secret)
            viewer = host.viewer
            commands, host.commands = host.commands, []
            return {"session": {"id": viewer.id, "offer": viewer.offer,
                                 "controlling": viewer.controlling, "control_epoch": viewer.control_epoch} if viewer else None,
                    "commands": [] if viewer and viewer.controlling else commands}

    def answer(self, owner: int, secret: str, answer: Answer):
        if answer.type != "answer":
            raise HTTPException(422, "Expected answer")
        with self.lock:
            host = self.verified(owner, secret)
            if not host.viewer or host.viewer.id != answer.session_id:
                raise HTTPException(404, "Desktop session expired")
            host.viewer.answer = {"type": "answer", "sdp": answer.sdp}

    def read(self, owner: int, sid: str) -> dict:
        with self.lock:
            return {"answer": self.viewer(owner, sid).answer}

    def control_viewer(self, owner: int, sid: str, enabled: bool):
        with self.lock:
            viewer = self.viewer(owner, sid)
            host = self.require(owner)
            if enabled and not host.control:
                raise HTTPException(403, "Host has not granted input control")
            if viewer.controlling != enabled:
                viewer.controlling = enabled
                viewer.control_epoch += 1
                host.authority += 1
                host.commands.clear()
            return {"controlling": viewer.controlling}

    def disconnect(self, owner: int, sid: str):
        with self.lock:
            viewer = self.viewer(owner, sid)
            host = self.require(owner)
            if viewer.controlling:
                host.authority += 1
            host.viewer = None

    def unregister(self, owner: int, secret: str):
        with self.lock:
            self.verified(owner, secret)
            del self.hosts[owner]

    def frame(self, owner: int, secret: str, data: bytes):
        with self.lock:
            host = self.verified(owner, secret)
            if not host.agent:
                raise HTTPException(403, "Agent observation is not enabled by the host")
            host.frame, host.frame_time = data, self.clock()

    def snapshot(self, owner: int) -> bytes:
        with self.lock:
            host = self.require(owner)
            if not host.agent or host.frame is None or self.clock() - host.frame_time > 5:
                raise HTTPException(409, "No fresh agent screen observation")
            return host.frame

    def agent_observation(self, owner: int):
        with self.lock:
            host = self.require(owner)
            if not host.control or (host.viewer and host.viewer.controlling):
                raise HTTPException(409, "Agent input disabled or human viewer has control")
            return self.snapshot(owner), host.frame_time, (host.secret, host.authority)

    def agent_batch(self, owner: int, commands: list[Input], authority=None):
        with self.lock:
            host = self.require(owner)
            if not host.agent or not host.control or (host.viewer and host.viewer.controlling):
                raise HTTPException(409, "Agent input disabled or human viewer has control")
            if authority is not None and authority != (host.secret, host.authority):
                raise HTTPException(409, "Input authority changed; restart from a fresh observation")
            if len(host.commands) + len(commands) > 2048:
                raise HTTPException(429, "Input queue full")
            host.commands.extend(command.model_dump() for command in commands)

    def clear_agent(self, owner: int, authority):
        with self.lock:
            host = self.host(owner)
            if host and authority == (host.secret, host.authority):
                host.commands.clear()

    def agent_input(self, owner: int, command: Input):
        self.agent_batch(owner, [command])


broker = Broker()


@router.get("/ice")
def ice_servers():
    # Owner-authenticated through the Edge router. Empty is direct LAN mode.
    return json.loads(os.getenv("THOTH_WEBRTC_ICE_SERVERS", "[]"))


@router.get("/status")
def status(user=Depends(get_current_user)):
    return broker.status(user.userId)


@router.post("/host")
def host_register(config: HostConfig, user=Depends(get_current_user)):
    return broker.register(user.userId, config)


@router.get("/host")
def host_poll(x_thoth_host: str = Header(max_length=128), user=Depends(get_current_user)):
    return broker.poll(user.userId, x_thoth_host)


@router.delete("/host", status_code=204)
def host_stop(x_thoth_host: str = Header(max_length=128), user=Depends(get_current_user)):
    broker.unregister(user.userId, x_thoth_host)
    return Response(status_code=204)


@router.post("/host/answer", status_code=204)
def host_answer(answer: Answer, x_thoth_host: str = Header(max_length=128), user=Depends(get_current_user)):
    broker.answer(user.userId, x_thoth_host, answer)
    return Response(status_code=204)


@router.post("/viewer")
def viewer_connect(offer: Description, user=Depends(get_current_user)):
    return broker.connect(user.userId, offer)


@router.get("/viewer/{sid}")
def viewer_read(sid: str, user=Depends(get_current_user)):
    return broker.read(user.userId, sid)


@router.post("/viewer/{sid}/control")
def viewer_control(sid: str, control: Control, user=Depends(get_current_user)):
    return broker.control_viewer(user.userId, sid, control.enabled)


@router.delete("/viewer/{sid}", status_code=204)
def viewer_disconnect(sid: str, user=Depends(get_current_user)):
    broker.disconnect(user.userId, sid)
    return Response(status_code=204)


@router.post("/host/frame", status_code=204)
async def host_frame(request: Request, x_thoth_host: str = Header(max_length=128), user=Depends(get_current_user)):
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > MAX_FRAME:
            raise HTTPException(413, "Frame too large")
    if not buf.startswith(b"\xff\xd8") or not buf.endswith(b"\xff\xd9"):
        raise HTTPException(415, "Expected JPEG")
    broker.frame(user.userId, x_thoth_host, bytes(buf))
    return Response(status_code=204)


@router.get("/agent/snapshot")
def snapshot(user=Depends(get_current_user)):
    return Response(broker.snapshot(user.userId), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/agent/input", status_code=202)
def agent_input(command: Input, user=Depends(get_current_user)):
    broker.agent_input(user.userId, command)
    return {"queued": True}
