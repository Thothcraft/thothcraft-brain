from . import health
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
async def submit(body: Turn, rt=chat, user=Depends(get_current_user)):
    rt.last_source = body.source.split(":")[0]
    from .live_reference import reference
    evidence = await reference(rt, body.text, user) if body.include_context and body.source != "minecraft" else {}
    return rt.conversation.submit(body, evidence=evidence)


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
async def open_voice(body: VoiceOpen, rt=chat, user=Depends(get_current_user)):
    from .live_reference import allows
    permitted = tuple(scope for scope in ("thoth:read","timeline:read") if allows(user,scope))
    return voice.issue(rt, body.source, permitted)


@router.websocket("/voice/stream")
async def audio(ws: WebSocket):
    try:
        rt = current()
    except HTTPException:
        await ws.close(code=1013)
        return
    await voice.connect(ws, rt)


@router.post("/voice/transcribe")
async def transcript(request: Request, rt=chat, user=Depends(get_current_user)):
    from server.edge import bounded_body
    from server.v1 import edge_timeline as timeline
    event_id = request.headers.get("X-Thoth-Timeline-Speech")
    if event_id is not None:
        timeline.require_owner(user, "timeline:write")
        try:
            event_id = str(uuid.UUID(event_id))
        except ValueError:
            raise HTTPException(422, "Invalid speech event ID") from None
    raw = await bounded_body(request, 4_000_000)
    received = timeline.clock()
    text = await asyncio.to_thread(voice.transcribe, raw)
    if event_id and text.strip():
        event = timeline.Observation(id="speech:" + event_id, ts=received, device="Mobile recording",
                                     kind="audio", label="Speech transcript", detail=text.strip()[:2000])
        def save(owner):
            with timeline.SessionLocal.begin() as db:
                timeline.record(db, owner, [event])
        await asyncio.to_thread(save, user.userId)
    return {"text": text}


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
    autostart: Literal[False] = False
    blocks: list[dict] | None = None


class TaskControl(BaseModel):
    action: Literal["replan", "confirm_android", "pause", "resume", "stop", "retry", "augment", "answer", "approve", "launch", "modify"]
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
    items = rt.tasks.inbox() + [dict(t, inbox="history") for t in rt.tasks.local_runs()]
    items.sort(key=lambda t: t.get("created") or 0, reverse=True)
    return {"tasks": items}


@router.post("/tasks")
async def create_task(body: TaskCreate, rt=permission("thoth:delegate")):
    from .tasks import plan_blocks
    template, params, title = body.template, body.params, body.title
    if not template and not body.blocks:
        if not body.text:
            raise HTTPException(422, "Pick a template or describe the task")
        planned = await asyncio.to_thread(plan_blocks, body.text)
        if planned["mode"] != "task":
            raise HTTPException(422, "Describe a supported task and its target device")
        return rt.tasks.create("composed", params, title or planned["title"], body.source,
                               autostart=False, blocks=planned["blocks"])
    if body.blocks:
        from .tasks import TEMPLATES
        if len(body.blocks) > 8 or any(
            not isinstance(b.get("template"), str) or b["template"] not in TEMPLATES
            or not isinstance(b.get("params", {}), dict)
            or not all(isinstance(v, str) for v in b.get("params", {}).values()) for b in body.blocks
        ):
            raise HTTPException(422, "Invalid task blocks")
        return rt.tasks.create("composed", params, title, body.source,
                               autostart=body.autostart, blocks=body.blocks)
    return rt.tasks.create(template, params, title, body.source, autostart=body.autostart)


class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    source: str = Field("desktop", max_length=96)
    turn_id: str = Field(default_factory=lambda: uuid.uuid4().hex, pattern=r"^[a-zA-Z0-9._:-]{1,100}$")
    autostart: Literal[False] = False


@router.get("/chat")
async def history(rt=read):
    return {"thread_id": "main", "turns": rt.store.turns(100)}


@router.post("/chat")
async def chat(body: ChatRequest, rt=permission("thoth:delegate"), user=Depends(get_current_user)):
    import hashlib
    from .tasks import plan_blocks
    if body.source == "minecraft":
        raise HTTPException(403, "Shared-world messages cannot enter the private owner thread")
    question = body.text.strip()
    if not question:
        raise HTTPException(422, "Empty message")
    digest = hashlib.sha256(("chat:" + question).encode()).hexdigest()
    db = rt.store.db
    async with rt.conversation.lock:
        old = db.execute("SELECT digest,answer,task_id FROM turns LEFT JOIN turn_tasks "
                         "ON turns.id=turn_tasks.turn_id WHERE turns.id=?", (body.turn_id,)).fetchone()
        if old:
            if old["digest"] != digest:
                raise HTTPException(409, "Message ID already used")
            if old["task_id"]:
                return {"mode": "task", "task": rt.tasks.task(old["task_id"]), "reply": old["answer"]}
            return {"mode": "reply", "reply": old["answer"]}
        prior = [{"question": t["question"][:500], "answer": t["answer"][:800]}
                 for t in rt.store.turns(8) if t["status"] == "done"] if rt.store.persona().memory_read else []
        if rt.store.persona().memory_read:
            situation = rt.store.context().current_situation
            if situation:
                prior.append({"context":str(situation)[:650]})
        started = time.monotonic()
        from .live_reference import reference, QUESTION, status_reply
        live = await reference(rt, question, user)
        if live and QUESTION.match(question):
            # This path only answers. Retrieved titles and labels cannot become task parameters.
            from .dispatch import route
            direct = status_reply(question, live)
            answer = {"reply":direct} if direct else await asyncio.to_thread(route, question, [{"current_records": live}])
            planned = {"mode":"reply","reply":answer.get("reply") or "I couldn't answer from the current records."}
        else:
            planned = await asyncio.to_thread(plan_blocks, question, prior)
        if planned["mode"] == "reply":
            answer = planned["reply"].strip()
            if not answer:
                raise HTTPException(503, "Empty model response")
            db.execute("INSERT INTO turns VALUES(?,?,?,?,?,?,?)",
                       (body.turn_id, body.source, question, answer, "done", time.time(), digest))
            result = {"mode": "reply", "reply": answer}
        else:
            task = rt.tasks.create("composed", {}, planned["title"], body.source, autostart=False,
                                   blocks=planned["blocks"], chat_turn=(body.turn_id, question, digest))
            result = {"mode": "task", "task": task, "reply": "Ready for review: " + task["title"]}
        rt.events.emit("turn.done", body.turn_id, body.source, text=result["reply"],
                       duration_ms=round(1000 * (time.monotonic() - started)))
        return result


@router.get("/dashboard")
async def dashboard(rt=owner):
    return health.snapshot(rt)


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, rt=read):
    return rt.tasks.task(task_id)


@router.post("/tasks/{task_id}/control")
async def control_task(task_id: str, body: TaskControl, rt=permission("thoth:delegate")):
    return rt.tasks.control(task_id, body.action, body.text, body.step, body.approve)


class GoogleCode(BaseModel):
    code: str = Field(min_length=4, max_length=2048)
    state: str = Field(pattern=r"^[a-f0-9]{32}$")


class AccountAction(BaseModel):
    collection: str = Field("files",max_length=30)
    action: Literal["select","remove","start","poll","resources"]
    account: str = Field("",max_length=320)
    state: str = Field("",max_length=64)


@router.get("/integrations")
async def integrations(rt=owner):
    from .integrations import catalog
    return catalog(rt.store)


@router.post("/integrations/google/start")
async def google_start(rt=owner, port: int=53682):
    from . import google
    state = uuid.uuid4().hex
    if not google.CLIENT_ID:
        raise HTTPException(409, "Configure the Thothcraft desktop OAuth client on your Brain first")
    if not 1024 <= port <= 65535:
        raise HTTPException(400, "Invalid local callback port")
    redirect=f"http://127.0.0.1:{port}/"
    verifier = google.new_verifier()
    # Independent authorizations allow phone and desktop to link different
    # accounts concurrently. The verifier never leaves the Brain for a client.
    now = time.time()
    pending = {k:v for k,v in rt.store.get("google_pending", {}).items() if v["expires"] > now}
    while len(pending) >= 8:
        del pending[min(pending, key=lambda key: pending[key]["expires"])]
    pending[state] = {"expires":now+600, "redirect":redirect, "verifier":verifier}
    rt.store.put("google_pending", pending)
    return {"auth_url": google.auth_url(state,redirect,verifier), "redirect_uri": redirect, "state": state}


@router.post("/integrations/google/code")
async def google_code(body: GoogleCode, rt=owner):
    from . import google, integrations
    sessions = rt.store.get("google_pending", {})
    pending = sessions.pop(body.state, None)
    if not pending or pending["expires"] <= time.time():
        raise HTTPException(400, "Invalid or expired authorization")
    rt.store.put("google_pending", sessions)
    try:
        token = await asyncio.to_thread(google.exchange, body.code, pending["redirect"], pending["verifier"])
    except Exception:
        raise HTTPException(400, "Google sign-in failed") from None
    email = token["email"]
    integrations.select(rt.store,"google",email,token=token)
    rt.events.emit("integration.connected", service="google", account=email)
    rt.tasks.integration_ready("google")
    return {"connected": True, "account": email}


@router.post("/integrations/{provider}")
async def integration_action(provider: Literal["google","obsidian","github","microsoft","overleaf"],
                             body: AccountAction, rt=owner):
    from . import integrations as connectors
    import httpx
    try:
        if body.action in ("start","poll"):
            return await connectors.exchange_device(rt.store,provider,None if body.action=="start" else body.state)
        if body.action=="resources":
            return {"items":await connectors.resources(rt.store,provider,body.collection,body.account)}
        connectors.select(rt.store,provider,body.account,remove=body.action=="remove")
        return connectors.catalog(rt.store)
    except (httpx.HTTPError, KeyError, ValueError, OSError):
        raise HTTPException(502,"Connection unavailable. Check access and reconnect.") from None
