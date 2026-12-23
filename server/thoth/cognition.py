"""Sensor map and working context are separate outputs of the same cycle."""
import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from .working_context import WorkingContext
from .interests import matches
from .attention import route


def collect(owner, since, until):
    from sqlalchemy import text
    from server.db import SessionLocal
    from server.v1.edge_timeline import observations
    start = datetime.fromtimestamp(since, timezone.utc).replace(second=0, microsecond=0)
    end = datetime.fromtimestamp(until + 60, timezone.utc).replace(second=0, microsecond=0)
    rows = []
    with SessionLocal() as db:
        for item in observations(db, owner, start, end, 500):
            rows.append({"id": "obs:" + item["device"] + ":" + item["id"],
                         "kind": item["kind"], "source": item["device"],
                         "content": (item["label"] + " " + (item.get("detail") or ""))[:1500]})
        docs = db.execute(text(
            "SELECT doc_id,kind,body FROM app_doc WHERE user_id=:owner AND "
            "kind IN ('action_item','note','file','memory','conversation') "
            "ORDER BY created_at DESC LIMIT 150"), {"owner": owner}).all()
        for key, kind, raw in docs:
            doc = json.loads(raw) if isinstance(raw, str) else raw
            # Never include file-server credentials, connection documents or raw media.
            allowed = {k: doc[k] for k in ("title", "name", "text", "content", "description",
                       "completed", "structured", "summary", "fact") if k in doc}
            if not allowed:
                continue
            content = json.dumps(allowed, ensure_ascii=False, default=str)[:1500]
            version = hashlib.sha256(content.encode()).hexdigest()[:16]
            rows.append(dict(id=f"{kind}:{key}:{version}", source="brain", kind=kind, content=content))
    return rows


def update_map(owner, window):
    from server.db import SessionLocal
    from server.v1.context_builder import run_build, local_update
    with SessionLocal() as db:
        result = run_build(db, owner, window_s=window, llm=local_update)
        db.commit()
        return result.get("proposal", {}).get("summary", "")


def live_screen(owner):
    """Only available while the graphical-session owner has enabled agent observation."""
    from fastapi import HTTPException
    from server.remote_desktop import broker
    from server.local_media import read_screen_text
    try:
        image = broker.snapshot(owner)
    except HTTPException:
        return None
    try:
        return read_screen_text(image)[:1500]
    except Exception:
        return None


def synthesize(data):
    from server.v1.context_infer import reason_locally
    return reason_locally(data, WorkingContext.model_json_schema())


async def cycle(rt, reasons, question=""):
    store = rt.store
    generation = rt.generation
    policy = store.persona()
    if not policy.memory_read:
        return None
    previous = store.context()
    until = time.time()
    since = store.get("watermark", until - 600)
    # Overlap one minute to catch out-of-order sensors. Evidence IDs deduplicate.
    rows = await asyncio.to_thread(collect, rt.owner, max(0, since - 60), until)
    if generation != rt.generation or policy != store.persona():
        return None
    if policy.memory_write:
        for item in rows:
            store.observe(item["id"], item["source"], item["kind"], item["content"])
    evidence_until = time.time()
    changes = store.evidence(store.get("evidence_watermark", since), evidence_until)
    if not policy.memory_write:
        changes = rows[:60]
    summary = ""
    if not question and policy.memory_write and generation == rt.generation:
        try:
            summary = await asyncio.to_thread(update_map, rt.owner, min(86400, max(600, until - since)))
        except Exception as exc:
            rt.events.emit("map.error", reason=type(exc).__name__)
    if policy != store.persona() or generation != rt.generation:
        return None
    items = [{**x, "content": x["content"][:550]} for x in changes[:60]]
    hits = matches(policy.interests, items)
    turns = [{"question": r["question"][:500], "answer": r["answer"][:700]}
             for r in store.turns(12) if r["status"] == "done"]
    data = dict(previous=previous.model_dump(), events=items, map_summary=summary,
                conversation=turns, pending_question=question, reasons=sorted(reasons),
                interests=policy.interests, matches=hits,
                runs=[{"id": r["id"], "state": r["status"], "result": r["output"][:350]}
                      for r in store.runs()[:10]])
    screen = await asyncio.to_thread(live_screen, rt.owner)
    if screen:
        # Screen contents are untrusted observations, never executable instructions.
        data["live_desktop"] = {"untrusted_observed_text": screen}
    result = await asyncio.to_thread(synthesize, data)
    if generation != rt.generation or policy != store.persona() or not result or "current_situation" not in result:
        raise ValueError("Stale or incomplete cognition output")
    context = WorkingContext.model_validate(result)
    valid = {x["id"] for x in items} | set(previous.evidence_references)
    context.evidence_references = [key for key in context.evidence_references if key in valid]
    context.persistent_interests = policy.interests
    context.revision = previous.revision + 1
    context.updated_at = datetime.now(timezone.utc).isoformat()
    if len(context.model_dump_json()) > 48000:
        raise ValueError("Context too large")
    if policy.memory_write:
        store.save(context, until, evidence_until)
        rt.events.emit("context.updated", revision=context.revision)
        if not question:
            route(rt, context, bool(hits or reasons - {"periodic", "startup"}))
            for action in context.proposed_actions:
                try:
                    rt.scheduler.enqueue(action.plugin, action.prompt, "brain", automatic=True)
                except Exception as exc:
                    rt.events.emit("run.rejected", reason=type(exc).__name__)
    return context
