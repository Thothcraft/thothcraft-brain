import asyncio
import json
import time
import uuid
from typing import Literal
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, WebSocket
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from server.auth import get_current_user
from .conversation import Turn
from .persona import Persona
from .runtime import current
from . import voice

router = APIRouter(prefix="/v1/thoth", tags=["thoth"])


def authorized(user, scope):
    from server.v1.app_compat import _local_owner
    if not _local_owner(user):
        raise HTTPException(403, "Owner required")
    scopes = getattr(user, "scopes", None)
    if scopes is None:
        scopes = getattr(user, "auth_scopes", None)
    if scopes is not None and (not scope or scope not in scopes):
        raise HTTPException(403, "Missing Thoth permission")
    return current(user)


def permission(scope):
    def dependency(user=Depends(get_current_user)):
        return authorized(user, scope)
    return Depends(dependency)


read = permission("thoth:read")
chat = permission("thoth:chat")
owner = permission(None)


@router.get("/state")
async def state(rt=read):
    return {"presence": rt.state, "thread_id": "main", "seq": rt.events.cursor,
            "persona": rt.store.persona(), "working_context": rt.store.context(),
            "turns": rt.store.turns(50), "active": list(rt.conversation.active),
            "runs": rt.store.runs()[:10]}


@router.put("/persona")
async def configure(body: Persona, rt=owner):
    rt.store.put("persona", body.model_dump())
    rt.generation += 1
    rt.events.emit("persona.updated")
    rt.trigger("persona")
    return body


@router.get("/interests")
async def interests(rt=read):
    return {"interests": rt.store.persona().interests}


@router.get("/runs")
async def runs(rt=read):
    return {"runs": rt.store.runs()}


class Delegate(BaseModel):
    prompt: str = Field(min_length=1, max_length=12000)
    plugin: Literal["coding", "timeline", "files", "interests", "embeddings"] = "coding"
    source: str = Field(default="sdk", min_length=1, max_length=96)
    run_id: str = Field(default_factory=lambda: uuid.uuid4().hex, min_length=1, max_length=100)


@router.post("/runs")
async def delegate(body: Delegate, rt=permission("thoth:delegate")):
    return rt.scheduler.enqueue(body.plugin, body.prompt, body.source, key="explicit:" + body.run_id)


class Observation(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex, min_length=1, max_length=100)
    source: str = Field(min_length=1, max_length=96)
    kind: Literal["page", "note", "file", "watch", "vision", "event"]
    content: str = Field(min_length=1, max_length=4000)
    significant: bool = False


@router.post("/observations")
async def observe(body: Observation, rt=permission("thoth:observe")):
    if not rt.store.persona().memory_write:
        raise HTTPException(403, "Memory writes disabled")
    stored = rt.store.observe(body.source + ":" + body.id, body.source, body.kind, body.content)
    if stored and body.significant:
        rt.trigger(body.kind)
    return {"stored": bool(stored)}


@router.post("/turns")
async def submit(body: Turn, rt=chat):
    rt.last_source = body.source.split(":")[0]
    return rt.conversation.submit(body)


@router.get("/events")
async def events(request: Request, after: int = Query(0, ge=0), turn_id: str | None = None,
                 poll: bool = False, last_event_id: int | None = Header(None), rt=read):
    cursor = max(after, last_event_id or 0)
    if poll:
        return {"events": rt.events.read(cursor, turn_id), "seq": rt.events.cursor}

    async def generate():
        async for event in rt.events.stream(cursor, turn_id):
            if await request.is_disconnected():
                return
            if not event:
                yield ": keepalive\n\n"
            else:
                yield f"id: {event['seq']}\ndata: {json.dumps(event)}\n\n"
    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


class Interrupt(BaseModel):
    turn_id: str | None = Field(None, max_length=100)


@router.post("/interrupt")
async def interrupt(body: Interrupt, rt=chat):
    result = rt.conversation.interrupt(body.turn_id)
    for session in list(rt.sessions.values()):
        if not body.turn_id or session.turn_id == body.turn_id:
            await session.stop()
    return result


class VoiceOpen(BaseModel):
    source: str = Field(default="mobile", min_length=1, max_length=96)


@router.post("/voice/session")
async def open_voice(body: VoiceOpen, rt=chat):
    return voice.issue(rt, body.source)


@router.websocket("/voice/stream")
async def audio(ws: WebSocket):
    try:
        rt = current()
    except HTTPException:
        await ws.close(code=1013)
        return
    await voice.connect(ws, rt)


@router.post("/voice/transcribe")
async def transcript(request: Request, rt=chat):
    from server.edge import bounded_body
    raw = await bounded_body(request, 4_000_000)
    return {"text": await asyncio.to_thread(voice.transcribe, raw)}


class Speak(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/voice/synthesize")
async def speech(body: Speak, rt=chat):
    from server.local_media import synthesize
    data = await asyncio.to_thread(synthesize, body.text, voice=rt.store.persona().voice)
    return Response(data, media_type="audio/wav", headers={"Cache-Control": "no-store"})
