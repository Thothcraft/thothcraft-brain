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
from . import voice, companion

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


@router.post("/companion")
async def workspace(body: companion.Client, response: Response, rt=owner):
    response.headers["Cache-Control"] = "no-store"
    if body.action == "timeline":
        from server.db import SessionLocal
        from server.v1.edge_timeline import timeline

        def read_timeline():
            from server.db import User
            with SessionLocal() as db:
                user = db.get(User, rt.owner)
                if not user:
                    raise HTTPException(403, "Owner required")
                return timeline(response, minutes=120, end=None, user=user, db=db)
        return await asyncio.to_thread(read_timeline)
    return await companion.dispatch(rt, body)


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


# ---- Task graphs -----------------------------------------------------------

class TaskCreate(BaseModel):
    template: str | None = Field(None, max_length=60)
    params: dict[str, str] = Field(default_factory=dict)
    text: str | None = Field(None, max_length=8000)
    title: str | None = Field(None, max_length=200)
    source: str = Field("desktop", max_length=96)
    autostart: bool = True
    blocks: list[dict] | None = None


class TaskControl(BaseModel):
    action: Literal["pause", "resume", "stop", "retry", "augment", "answer", "approve", "launch", "modify"]
    text: str = Field("", max_length=8000)
    step: str | None = Field(None, max_length=200)
    approve: bool | None = None


@router.get("/templates")
async def templates(rt=read):
    from .tasks import TEMPLATES
    return {"templates": [{"id": k, "title": v["title"], "summary": v["summary"], "params": v["params"],
                           "steps": [s["id"] for s in v["steps"]]} for k, v in TEMPLATES.items()]}


@router.get("/tasks")
async def tasks(rt=read):
    items = rt.tasks.list() + rt.tasks.local_runs()
    items.sort(key=lambda t: t.get("created") or 0, reverse=True)
    return {"tasks": items[:40]}


@router.post("/tasks")
async def create_task(body: TaskCreate, rt=permission("thoth:delegate")):
    from .tasks import plan
    template, params, title = body.template, body.params, body.title
    if not template:
        if not body.text:
            raise HTTPException(422, "Pick a template or describe the task")
        planned = await asyncio.to_thread(plan, body.text)
        template, params, title = planned["template"], planned["params"], title or planned["title"]
    if body.blocks:
        return rt.tasks.create("composed", params, title, body.source,
                               autostart=body.autostart, blocks=body.blocks)
    return rt.tasks.create(template, params, title, body.source, autostart=body.autostart)


class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    source: str = Field("desktop", max_length=96)
    autostart: bool = False


@router.post("/chat")
async def chat(body: ChatRequest, rt=permission("thoth:delegate")):
    # Fast reply for conversation; approval-gated task graph for requests to act.
    from .tasks import plan_blocks
    planned = await asyncio.to_thread(plan_blocks, body.text)
    if planned["mode"] == "reply":
        return {"mode": "reply", "reply": planned["reply"]}
    task = rt.tasks.create("composed", {}, planned["title"], body.source,
                           autostart=body.autostart, blocks=planned["blocks"])
    return {"mode": "task", "task": task}


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, rt=read):
    return rt.tasks.task(task_id)


@router.post("/tasks/{task_id}/control")
async def control_task(task_id: str, body: TaskControl, rt=permission("thoth:delegate")):
    return rt.tasks.control(task_id, body.action, body.text, body.step, body.approve)


class GoogleCode(BaseModel):
    code: str = Field(min_length=4, max_length=2048)


@router.get("/integrations")
async def integrations(rt=read):
    from . import google
    return {"google": {"connected": bool(google.account(rt.store)), "account": google.account(rt.store)}}


@router.post("/integrations/google/start")
async def google_start(rt=owner):
    from . import google
    state = uuid.uuid4().hex
    rt.store.put("google_state", state)
    return {"auth_url": google.auth_url(state), "redirect_uri": google.REDIRECT, "state": state}


@router.post("/integrations/google/code")
async def google_code(body: GoogleCode, rt=owner):
    from . import google
    try:
        token = await asyncio.to_thread(google.exchange, body.code)
        rt.store.put("google_token", token)
        email = token["email"]
    except Exception as exc:
        raise HTTPException(400, f"Google sign-in failed: {type(exc).__name__}")
    rt.events.emit("integration.connected", service="google", account=email)
    rt.tasks.integration_ready("google")
    return {"connected": True, "account": email}
