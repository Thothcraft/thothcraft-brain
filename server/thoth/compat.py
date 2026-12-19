"""Adapters for legacy main-thread endpoints; named chats remain isolated."""
import json
import time
import uuid
from datetime import datetime, timezone
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from .conversation import Turn
from .gateway import authorized


def migrate(rt, force=False):
    if rt.store.get("migrated") and not force:
        return
    from server.db import Query, SessionLocal
    with SessionLocal() as db:
        rows = db.query(Query).filter_by(userId=rt.owner, chatId="main").order_by(Query.created_at, Query.queryId)
        for row in rows.yield_per(100):
            ts = row.created_at.replace(tzinfo=timezone.utc).timestamp() if row.created_at else time.time()
            rt.store.db.execute("INSERT OR IGNORE INTO turns VALUES(?,?,?,?,?,?,?)",
                ("legacy-" + str(row.queryId), "legacy", row.query_text or "", row.response or "",
                 "done" if row.response else "interrupted", ts, "legacy"))
    rt.store.put("migrated", True)


def history(user, limit, offset=0):
    from server.v1.app_compat import _wire_message
    rt = authorized(user, "thoth:read")
    result = []
    for row in rt.store.turns(limit, offset):
        stamp = datetime.fromtimestamp(row["created"], timezone.utc).isoformat()
        for sender, field, suffix in (("human", "question", "-u"), ("ai", "answer", "-a")):
            if row[field]:
                item = _wire_message(row["turn_id"] + suffix, sender, row[field], stamp)
                item.update(turn_id=row["turn_id"], source=row["source"], thread_id="main")
                result.append(item)
    return result


def clear(user):
    rt = authorized(user, None)
    for key in list(rt.conversation.active):
        rt.conversation.interrupt(key)
    rt.generation += 1
    db = rt.store.db
    count = db.execute("DELETE FROM turns").rowcount
    db.execute("DELETE FROM events WHERE kind LIKE 'turn.%' OR kind='proactive' OR kind='speech.stop'")
    db.execute("DELETE FROM revisions")
    rt.events.emit("thread.cleared")
    return count


def prepare(user, db, payload):
    from server.v1.app_compat import _get
    from server.v1.edge_timeline import chat_evidence
    rt = authorized(user, "thoth:chat")
    selected = payload.get("context")
    refs = {}
    if isinstance(selected, dict) and selected.get("type") == "timeline":
        refs["timeline"] = chat_evidence(db, rt.owner, selected)
    if keys := payload.get("file_ids"):
        if not isinstance(keys, list) or len(keys) > 8 or any(not isinstance(key, str) for key in keys):
            raise HTTPException(422, "Select up to eight text attachments")
        files = [_get(db, user, "chat_file", key) for key in keys]
        if sum(len(f["text"]) for f in files) > 8000:
            raise HTTPException(422, "Attachments exceed 8000 characters")
        refs["files"] = [{"name": f["name"], "text": f["text"]} for f in files]
    try:
        turn = Turn(text=payload["text"], turn_id=payload.get("turn_id") or uuid.uuid4().hex,
                    source=payload.get("source") or "mobile", context=refs or None,
                    complex=payload.get("reasoning_effort") == "high")
    except ValidationError:
        raise HTTPException(422, "Invalid Thoth turn") from None
    db.rollback()
    rt.last_source = turn.source.split(":")[0]
    rt.conversation.submit(turn)
    return rt, turn


def legacy_stream(user, db, payload):
    from server.v1.app_compat import _sse_frame, _wire_message
    rt, turn = prepare(user, db, payload)

    async def generate():
        async for event in rt.events.stream(0, turn.turn_id):
            if not event:
                yield ": keepalive\n\n"
                continue
            kind = event["type"]
            text = event["data"].get("text", "")
            if kind == "turn.delta":
                yield "data: " + text.replace("\r", "").replace("\n", "__CRLF__") + "\n\n"
            elif kind == "turn.done":
                yield _sse_frame("done", _wire_message(turn.turn_id + "-a", "ai", text))
            elif kind in ("turn.error", "turn.interrupted"):
                yield "error: " + json.dumps({"message": kind, "error": kind}) + "\n\n"

    return StreamingResponse(generate(), media_type="text/plain",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no",
                                      "X-Thoth-Turn": turn.turn_id})
