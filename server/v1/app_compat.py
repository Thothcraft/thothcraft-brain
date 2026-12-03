"""Mobile/desktop app surface — the endpoints the Thothcraft app's home
tabs load on start (conversations, memories, action items, folders,
people). Without them the app shows "something went wrong".

Documents are stored per user as JSON in ``app_doc`` (kind, doc_id) so
conversations created by any device — phone, desktop, Room1 — appear in
one history. Shapes match the app's decoders: conversation/memory/folder
lists are bare JSON arrays; action items use ``{"action_items", "has_more"}``.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import struct
import tempfile
import threading
import uuid
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import (APIRouter, BackgroundTasks, Body, Depends, File, Header,
                     HTTPException, Query, Request, UploadFile)
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import desc, func, text
from sqlalchemy.orm import Session

from server import privacy
from server.auth import get_current_user
from server.db import Query as ChatRecord, User, get_db, get_db_session
from server.inference_auth import inference_call
from server.omi_port import extract as omi_extract
from server.omi_port import review as omi_review

logger = logging.getLogger(__name__)

router = APIRouter(tags=["app"])          # mounted under /v1
root_router = APIRouter(tags=["app"])     # mounted at / (v2/v3 paths)

_KINDS = {"conversation", "memory", "action_item", "folder", "person", "activity"}


def _normalize(kind: str, doc: Dict[str, Any],
               user: Optional[User] = None) -> Dict[str, Any]:
    """Guarantee keys the app's generated wire models require present.

    ``requiredField: true, nullable: true`` entries throw FormatException on a
    *missing* key even though null is legal — older/in-progress docs stored
    without them would otherwise crash the whole list parse.
    """
    if kind == "conversation":
        doc.setdefault("started_at", None)
        doc.setdefault("finished_at", None)
        doc.setdefault("created_at", _now())
        doc.setdefault("status", "completed")
        doc.setdefault("structured", {"title": "", "overview": "", "emoji": "",
                                      "category": "other", "action_items": [], "events": []})
        doc.setdefault("transcript_segments", [])
        doc.setdefault("discarded", False)
        doc.setdefault("source", "phone")
    if kind == "memory":
        doc.setdefault("created_at", _now())
        doc.setdefault("updated_at", doc["created_at"])
        if user is not None:
            doc.setdefault("uid", str(user.userId))
    return doc


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _list(db: Session, user: User, kind: str, limit: int, offset: int) -> List[Dict[str, Any]]:
    rows = db.execute(text(
        "SELECT body FROM app_doc WHERE user_id = :u AND kind = :k "
        "ORDER BY created_at DESC LIMIT :l OFFSET :o"),
        {"u": user.userId, "k": kind, "l": limit, "o": offset}).fetchall()
    out = []
    for (body,) in rows:
        try:
            out.append(_normalize(kind, json.loads(body), user))
        except (TypeError, ValueError):
            continue
    return out


def _get(db: Session, user: User, kind: str, doc_id: str) -> Dict[str, Any]:
    row = db.execute(text(
        "SELECT body FROM app_doc WHERE user_id = :u AND kind = :k AND doc_id = :d"),
        {"u": user.userId, "k": kind, "d": doc_id}).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"{kind} not found")
    return _normalize(kind, json.loads(row[0]), user)


def _put(db: Session, user: User, kind: str, doc: Dict[str, Any]) -> Dict[str, Any]:
    doc_id = str(doc.get("id") or uuid.uuid4())
    doc["id"] = doc_id
    doc.setdefault("created_at", _now())
    _normalize(kind, doc, user)
    db.execute(text(
        "INSERT INTO app_doc (user_id, kind, doc_id, body, created_at) "
        "VALUES (:u, :k, :d, :b, CURRENT_TIMESTAMP) "
        "ON CONFLICT (user_id, kind, doc_id) DO UPDATE SET body = EXCLUDED.body"),
        {"u": user.userId, "k": kind, "d": doc_id, "b": json.dumps(doc)})
    db.commit()
    return doc


def _delete(db: Session, user: User, kind: str, doc_id: str) -> None:
    db.execute(text(
        "DELETE FROM app_doc WHERE user_id = :u AND kind = :k AND doc_id = :d"),
        {"u": user.userId, "k": kind, "d": doc_id})
    db.commit()


# -- conversations --------------------------------------------------------------

@router.get("/conversations")
async def list_conversations(limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                             user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _list(db, user, "conversation", limit, offset)


@router.post("/conversations")
async def create_conversation(payload: Dict[str, Any] = Body(...),
                              user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    payload.setdefault("structured", {"title": "", "overview": "", "emoji": "", "category": "other",
                                      "action_items": [], "events": []})
    payload.setdefault("transcript_segments", [])
    payload.setdefault("status", "completed")
    payload.setdefault("discarded", False)
    payload.setdefault("source", "phone")
    return _put(db, user, "conversation", payload)


@router.post("/conversations/from-segments")
async def conversation_from_segments(payload: Dict[str, Any] = Body(...),
                                     user: User = Depends(get_current_user),
                                     db: Session = Depends(get_db)):
    """OMI-F4 intake: transcript segments → finalized conversation on the edge.

    Runs the ported structuring pipeline (LLM when a local endpoint is
    configured, deterministic minimum otherwise), persists extracted action
    items, and emits each extracted memory as a D6 typed change on
    /v1/review/changes — never a silent write.
    """
    raw = payload.get("transcript_segments") or []
    if not isinstance(raw, list):
        raise HTTPException(422, "transcript_segments must be a list")
    segments: List[Dict[str, Any]] = []
    for s in raw[:1000]:
        if not isinstance(s, dict) or not str(s.get("text") or "").strip():
            continue
        segments.append({
            "id": str(s.get("id") or uuid.uuid4()),
            "text": str(s["text"]),
            "speaker": str(s.get("speaker") or "SPEAKER_00"),
            "is_user": bool(s.get("is_user", False)),
            "start": float(s.get("start") or 0.0),
            "end": float(s.get("end") or 0.0),
        })
    if not segments:
        raise HTTPException(422, "transcript_segments has no usable text")

    source = str(payload.get("source") or "unknown")
    structured = omi_extract.structure_from_segments(segments, user_name=user.username)
    now = datetime.now(timezone.utc)
    duration = max(s["end"] for s in segments)
    conv: Dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "created_at": now.isoformat(),
        "started_at": payload.get("started_at")
                      or (now - timedelta(seconds=duration)).isoformat(),
        "finished_at": payload.get("finished_at") or now.isoformat(),
        "source": source,
        "status": "completed",
        "discarded": False,
        "transcript_segments": segments,
        "structured": structured,
    }
    if payload.get("geolocation") is not None:
        conv["geolocation"] = payload["geolocation"]
    _put(db, user, "conversation", conv)

    for item in structured.get("action_items") or []:
        item = dict(item)
        item["conversation_id"] = conv["id"]
        _put(db, user, "action_item", item)

    for mem in omi_extract.extract_memories(segments, user_name=user.username):
        mem_doc = {
            "id": str(uuid.uuid4()),
            "content": mem["content"],
            "category": mem.get("category") or "system",
            "visibility": "private",
            "uid": str(user.userId),
            "created_at": _now(),
            "updated_at": _now(),
        }
        _put(db, user, "memory", mem_doc)
        omi_review.propose(
            db, user, op="add", target_kind="memory", doc_id=mem_doc["id"],
            payload=mem_doc,
            provenance={"kind": "conversation_extraction",
                        "conversation_id": conv["id"], "source": source})
    return conv


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, user: User = Depends(get_current_user),
                           db: Session = Depends(get_db)):
    return _get(db, user, "conversation", conversation_id)


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str, user: User = Depends(get_current_user),
                              db: Session = Depends(get_db)):
    _delete(db, user, "conversation", conversation_id)
    return {"status": "ok"}


# -- action items / folders / people -------------------------------------------

@router.get("/action-items")
async def list_action_items(limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                            user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    items = _list(db, user, "action_item", limit + 1, offset)
    return {"action_items": items[:limit], "has_more": len(items) > limit}


@router.post("/action-items")
async def create_action_item(payload: Dict[str, Any] = Body(...),
                             user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    payload.setdefault("completed", False)
    return _put(db, user, "action_item", payload)


@router.get("/folders")
async def list_folders(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _list(db, user, "folder", 200, 0)


@router.get("/users/people")
async def list_people(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _list(db, user, "person", 500, 0)


# -- activity timeline (physical + digital, every device) ----------------------
# One event = {ts, device: phone|desktop|room1|watch|necklace|earbuds,
#              kind: physical|digital, label, detail?, duration_s?}.

@router.post("/activity")
async def post_activity(payload: Dict[str, Any] = Body(...),
                        user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    events = payload.get("events") if isinstance(payload.get("events"), list) else [payload]
    stored = 0
    for ev in events[:500]:
        if not isinstance(ev, dict) or not ev.get("label"):
            continue
        ev = {k: ev[k] for k in ("id", "ts", "device", "kind", "label", "detail", "duration_s") if k in ev}
        ev.setdefault("ts", _now())
        ev["kind"] = ev.get("kind") if ev.get("kind") in ("physical", "digital") else "digital"
        _put(db, user, "activity", ev)
        stored += 1
    return {"status": "ok", "stored": stored}


@router.get("/activity")
async def get_activity(limit: int = Query(200, ge=1, le=1000),
                       user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    events = _list(db, user, "activity", limit, 0)
    return {"events": sorted(events, key=lambda e: str(e.get("ts", "")), reverse=True)}


# -- memories (v3 namespace) -----------------------------------------------------

@root_router.get("/v3/memories")
async def list_memories(limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                        user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _list(db, user, "memory", limit, offset)


@root_router.post("/v3/memories")
async def create_memory(payload: Dict[str, Any] = Body(...),
                        user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    payload.setdefault("category", "other")
    payload.setdefault("visibility", "private")
    return _put(db, user, "memory", payload)


@root_router.delete("/v3/memories/{memory_id}")
async def delete_memory(memory_id: str, user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    _delete(db, user, "memory", memory_id)
    return {"status": "ok"}


# -- WAL audio sync (v2) -------------------------------------------------------
#
# The app's pendant WAL upload path: POST /v2/sync-local-files accepts
# framed .bin files ([u32 LE pkt_len][opus packet]* @16 kHz mono), answers
# 202 + job_id, and the reconciler polls GET /v2/sync-local-files/{job_id}
# in the app's SyncJobStatusResponse shape. The job decodes opus → WAV,
# transcribes via the same OpenAI path as /v1/chat/transcribe, and stores
# a conversation doc so the recording lands in the user's history.

_SYNC_JOBS: Dict[str, Dict[str, Any]] = {}
_SYNC_JOBS_LOCK = threading.Lock()
_MAX_SYNC_FRAME_BYTES = 4 * 1024 * 1024
_SYNC_TMP = Path(tempfile.gettempdir()) / "thoth_sync"
_OPUS_RATE = 16000


def _decode_wal_bin(path: str) -> tuple:
    """framed .bin → (wav_bytes, duration_seconds)."""
    try:
        import opuslib
    except Exception as exc:
        raise RuntimeError(
            "opuslib unavailable — libopus is required on the server image") from exc
    decoder = opuslib.Decoder(_OPUS_RATE, 1)
    pcm = bytearray()
    with open(path, "rb") as f:
        while True:
            hdr = f.read(4)
            if len(hdr) < 4:
                break
            (n,) = struct.unpack("<I", hdr)
            if n == 0 or n > _MAX_SYNC_FRAME_BYTES:
                break
            pkt = f.read(n)
            if len(pkt) < n:
                break
            pcm += decoder.decode(pkt, frame_size=5760)
    if not pcm:
        raise ValueError("no decodable opus frames")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_OPUS_RATE)
        w.writeframes(bytes(pcm))
    return buf.getvalue(), len(pcm) / (2 * _OPUS_RATE)


def _title_for(transcript: str) -> str:
    """Short conversation title via the chat model; falls back silently."""
    try:
        from openai import OpenAI
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            return ""
        client = OpenAI(api_key=api_key)
        resp = client.chat.completions.create(
            model=os.getenv("CHAT_TITLE_MODEL", "gpt-4o-mini"),
            temperature=0.3,
            max_tokens=16,
            messages=[
                {"role": "system", "content":
                 "Title this transcript in 6 words or fewer. Reply with the title only."},
                {"role": "user", "content": transcript[:4000]},
            ])
        return (resp.choices[0].message.content or "").strip().strip('"')
    except Exception:
        return ""


def _run_sync_job(job_id: str, user_id: str, paths: List[str],
                  started_s: Optional[float], finished_s: Optional[float],
                  geolocation: Optional[str]) -> None:
    job = _SYNC_JOBS.get(job_id)
    if job is None:
        return
    from .chat import _openai_transcribe  # deferred — avoids an import cycle
    texts: List[str] = []
    durations: List[float] = []
    try:
        with get_db_session() as db:
            user = db.query(User).filter(User.userId == user_id).first()
            if user is None:
                raise RuntimeError("user row missing")
            for path in paths:
                try:
                    wav, dur = _decode_wal_bin(path)
                    text_out = _openai_transcribe("audio.wav", wav, "audio/wav")
                    if text_out.strip():
                        texts.append(text_out.strip())
                        durations.append(dur)
                        job["successful_segments"] += 1
                except Exception:
                    job["failed_segments"] += 1
                job["processed_segments"] += 1
            if texts:
                transcript = " ".join(texts)
                start_dt = (datetime.fromtimestamp(started_s, timezone.utc)
                            if started_s else datetime.now(timezone.utc))
                end_dt = (datetime.fromtimestamp(finished_s, timezone.utc)
                          if finished_s else datetime.now(timezone.utc))
                conv: Dict[str, Any] = {
                    "id": str(uuid.uuid4()),
                    "created_at": _now(),
                    "started_at": start_dt.isoformat(),
                    "finished_at": end_dt.isoformat(),
                    "source": "device_sync",
                    "status": "completed",
                    "discarded": False,
                    "transcript_segments": [
                        {"id": str(uuid.uuid4()), "text": t, "start": 0.0,
                         "end": d, "is_user": False, "speaker": "SPEAKER_00",
                         "speech_profile_processed": True}
                        for t, d in zip(texts, durations)],
                    "structured": {
                        "title": _title_for(transcript) or "Recording",
                        "overview": transcript[:400],
                        "emoji": "",
                        "category": "other",
                        "action_items": [],
                        "events": [],
                    },
                }
                if geolocation:
                    try:
                        conv["geolocation"] = json.loads(geolocation)
                    except (ValueError, TypeError):
                        pass
                _put(db, user, "conversation", conv)
                job["conversation_id"] = conv["id"]
            failed = job["failed_segments"]
            job["status"] = ("failed" if failed and not texts else
                             "partial_failure" if failed else "completed")
    except Exception as exc:
        job["status"] = "failed"
        job["error"] = str(exc)[:300]
    finally:
        for path in paths:
            try:
                os.unlink(path)
            except OSError:
                pass
        job["result"] = {"total_segments": job["total_segments"],
                         "failed_segments": job["failed_segments"],
                         "new_memories": [], "updated_memories": []}


@root_router.post("/v2/sync-local-files")
async def sync_local_files(background_tasks: BackgroundTasks,
                           files: List[UploadFile] = File(...),
                           user: User = Depends(get_current_user),
                           audio_start_seconds: Optional[float] = Query(None),
                           audio_end_seconds: Optional[float] = Query(None),
                           x_omi_conversation_geolocation: Optional[str] =
                           Header(None)):
    privacy.require(user, "cloud_processing")
    if not files:
        raise HTTPException(422, "no files")
    _SYNC_TMP.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex
    paths: List[str] = []
    try:
        for f in files:
            data = await f.read()
            if not data:
                continue
            p = _SYNC_TMP / f"{job_id}-{len(paths)}.bin"
            p.write_bytes(data)
            paths.append(str(p))
    except Exception:
        for p in paths:
            try:
                os.unlink(p)
            except OSError:
                pass
        raise
    if not paths:
        raise HTTPException(422, "empty upload")
    geo = x_omi_conversation_geolocation
    with _SYNC_JOBS_LOCK:
        _SYNC_JOBS[job_id] = {
            "job_id": job_id, "user_id": user.userId, "lane": "fresh",
            "status": "processing", "total_segments": len(paths),
            "processed_segments": 0, "successful_segments": 0,
            "failed_segments": 0, "poll_after_ms": 10000,
        }
    background_tasks.add_task(_run_sync_job, job_id, user.userId, paths,
                              audio_start_seconds, audio_end_seconds, geo)
    return JSONResponse(202, {"job_id": job_id, "lane": "fresh",
                            "poll_after_ms": 10000, "status": "processing",
                            "total_files": len(paths),
                            "total_segments": len(paths)})


@root_router.get("/v2/sync-local-files/{job_id}")
async def sync_job_status(job_id: str,
                          user: User = Depends(get_current_user)):
    job = _SYNC_JOBS.get(job_id)
    if job is None or job.get("user_id") != user.userId:
        raise HTTPException(404, "unknown job")
    return {k: v for k, v in job.items() if k != "user_id"}


# -- chat surface (v2/messages) ------------------------------------------------
#
# The app's chat tab talks to GET/POST/DELETE /v2/messages. POST is an SSE-ish
# line stream of `\n\n`-delimited frames (`think:`/`data:`/`message:`/`done:`/
# `error:`); the terminal `done:` frame carries a base64 ServerMessage. Brain
# answers through the same OpenAI path as /v1/chat and persists turns in the
# shared `query` transcript.


def _wire_message(msg_id: str, sender: str, text: str,
                  created_at: Optional[str] = None) -> Dict[str, Any]:
    """Minimal ServerMessage JSON — both GeneratedMessage and
    GeneratedResponseMessage only require id/created_at/sender/text/type."""
    return {
        "id": msg_id,
        "created_at": created_at or _now(),
        "text": text,
        "sender": sender,  # "human" | "ai"
        "type": "text",
        "files": [], "files_id": [],
        "memories": [], "memories_id": [],
        "reported": False,
        "from_external_integration": False,
        "ask_for_nps": False,
    }


def _sse_frame(kind: str, payload: Dict[str, Any]) -> str:
    return f"{kind}: {base64.b64encode(json.dumps(payload).encode()).decode()}\n\n"


def _chat_rows(db: Session, user_id: int, session: str,
               limit: int, offset: int = 0) -> List[ChatRecord]:
    rows = (db.query(ChatRecord)
            .filter(ChatRecord.userId == user_id,
                    ChatRecord.chatId == session)
            .order_by(desc(ChatRecord.created_at), desc(ChatRecord.queryId))
            .offset(offset).limit(limit).all())
    rows.reverse()
    return rows


@root_router.get("/v2/messages")
async def list_chat_messages(chat_session_id: Optional[str] = None,
                             limit: int = Query(100, ge=1, le=500),
                             offset: int = Query(0, ge=0),
                             user: User = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    out: List[Dict[str, Any]] = []
    for r in _chat_rows(db, user.userId, chat_session_id or "main", limit, offset):
        stamp = r.created_at.isoformat() + "Z" if r.created_at else None
        out.append(_wire_message(f"{r.queryId}-u", "human", r.query_text or "", stamp))
        if r.response:
            out.append(_wire_message(f"{r.queryId}-a", "ai", r.response, stamp))
    return out


@root_router.delete("/v2/messages")
async def clear_chat_messages(chat_session_id: Optional[str] = None,
                              user: User = Depends(get_current_user),
                              db: Session = Depends(get_db)):
    db.query(ChatRecord).filter(
        ChatRecord.userId == user.userId,
        ChatRecord.chatId == (chat_session_id or "main")).delete()
    db.commit()
    return _wire_message(str(uuid.uuid4()), "ai", "Chat cleared.")


def _record_docs(db: Session, user: User) -> List[tuple]:
    rows = db.execute(text(
        "SELECT kind, body FROM app_doc WHERE user_id = :u "
        "AND kind IN ('conversation', 'memory', 'action_item')"),
        {"u": user.userId}).fetchall()
    docs: List[tuple] = []
    for kind, body in rows:
        try:
            doc = json.loads(body)
        except (TypeError, ValueError):
            continue
        if isinstance(doc, dict):
            docs.append((kind, doc))
    return docs


@root_router.post("/v2/messages")
async def post_chat_message(request: Request,
                            user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    """OMI-F5: one chat turn as real SSE (data: deltas + terminal done: frame).

    Answers through the local model when an endpoint is configured; with no
    model the edge still answers what it can ground in the user's stored
    conversations/memories/action items — retrieval first, model optional.
    """
    from server.v1.chat import (_MAX_HISTORY_CHARS, _SYSTEM_PROMPT,
                                _chat_context, _load_config, _openai_answer)
    body = await request.json()
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(422, "text required")
    session = (request.query_params.get("chat_session_id")
               or body.get("chat_session_id") or "main")

    snippets = omi_extract.retrieve_snippets(_record_docs(db, user), text)

    messages: List[Dict[str, Any]] = [{"role": "system", "content": _SYSTEM_PROMPT}]
    try:
        ctx = _chat_context(db, user.userId, user,
                            cfg=_load_config(db, user.userId))
        if ctx:
            messages.append({"role": "user", "content": "[context bundle]\n"
                             + json.dumps(ctx, default=str)[:60_000]})
            messages.append({"role": "assistant",
                             "content": "Understood — I will answer only from "
                                        "that bundle plus what you send."})
    except Exception:
        logger.exception("v2/messages context build failed for user %s", user.userId)
    if snippets:
        messages.append({"role": "user", "content":
                         "[records] Ground the answer in these stored items "
                         "when relevant:\n" + "\n".join(f"- {s}" for s in snippets)})
        messages.append({"role": "assistant",
                         "content": "Understood — I will cite those records."})
    for r in _chat_rows(db, user.userId, session, 6):
        if r.query_text:
            messages.append({"role": "user", "content": r.query_text[:_MAX_HISTORY_CHARS]})
        if r.response:
            messages.append({"role": "assistant", "content": r.response[:_MAX_HISTORY_CHARS]})
    messages.append({"role": "user", "content": text})

    answer: Optional[str] = None
    quota_error = False
    try:
        with inference_call(db, user, kind="chat_query") as meter:
            parsed = await asyncio.to_thread(
                _openai_answer, messages, tier="standard", usage_out=meter)
        answer = parsed.get("answer") or None
    except HTTPException as exc:
        quota_error = exc.status_code == 402
        if quota_error:
            answer = None
    except Exception:
        logger.exception("v2/messages answer failed for user %s", user.userId)

    if quota_error:
        return Response(content="error:402:Monthly chat allowance reached.\n\n",
                        media_type="text/event-stream")
    if answer is None:
        if snippets:
            joined = " ".join(snippets[:2])
            answer = ("I can't reach a model right now, but your records say: "
                      + joined)
        else:
            return Response(
                content='error: {"message":"chat is unavailable right now — '
                        'no local model is configured","error":"unavailable"}\n\n',
                media_type="text/event-stream")

    try:
        db.add(ChatRecord(userId=user.userId, chatId=session,
                          query_text=text, response=answer))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("v2/messages transcript save failed for user %s", user.userId)

    done = _sse_frame("done", _wire_message(str(uuid.uuid4()), "ai", answer))

    def _frames():
        words = answer.split(" ")
        step = 8
        for i in range(0, len(words), step):
            delta = " ".join(words[i:i + step])
            if i + step < len(words):
                delta += " "
            yield f"data: {delta}\n\n"
        yield done

    return StreamingResponse(_frames(), media_type="text/event-stream")


@root_router.get("/v2/chat-sessions")
async def list_chat_sessions(user: User = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    rows = (db.query(ChatRecord.chatId, func.min(ChatRecord.created_at))
            .filter(ChatRecord.userId == user.userId)
            .group_by(ChatRecord.chatId).all())
    sessions = [{"id": str(cid or "main"),
                 "created_at": (ts.isoformat() + "Z") if ts else _now(),
                 "title": None}
                for cid, ts in rows]
    if not any(s["id"] == "main" for s in sessions):
        sessions.insert(0, {"id": "main", "created_at": _now(), "title": None})
    return sessions


@root_router.post("/v2/initial-message")
async def initial_message(user: User = Depends(get_current_user)):
    return _wire_message(str(uuid.uuid4()), "ai",
                         "Hey, ask me anything about your conversations, "
                         "devices, or day.")


# -- review surface ------------------------------------------------------------
#
# The review tab ("questions") reads GET /v2/review/items. Brain has no
# review-suggestion pipeline yet, so the honest empty state beats a 404 —
# items land here once room1 starts proposing them.


@root_router.get("/v2/review/items")
async def review_items(user: User = Depends(get_current_user)):
    # remaining_today is a required field in both wire versions.
    return {"items": [], "remaining_today": 0}


@root_router.post("/v2/review/items/{item_id}/answer")
async def review_item_answer(item_id: str, payload: Dict[str, Any] = Body(default={}),
                             user: User = Depends(get_current_user)):
    return {"applied": False, "item_id": item_id, "remaining_today": 0}


@router.get("/review/changes")
async def review_changes(user: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    return {"changes": omi_review.list_changes(db, user)}


@router.post("/review/changes/{change_id}/undo")
async def review_change_undo(change_id: str, user: User = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    change = omi_review.undo(db, user, change_id)
    if change is None:
        raise HTTPException(404, "unknown change")
    return change


@router.post("/review/changes/{change_id}/redo")
async def review_change_redo(change_id: str, user: User = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    change = omi_review.redo(db, user, change_id)
    if change is None:
        raise HTTPException(404, "unknown change")
    return change


# -- profile -------------------------------------------------------------------
#
# The app boots UserProvider off GET /v1/users/profile and treats a failure as
# fatal (home shows "something went wrong"). Only `uid` is required by the wire
# model; everything else is optional metadata.


@router.get("/users/profile")
async def user_profile(user: User = Depends(get_current_user)):
    return {
        "uid": user.firebase_uid or user.username,
        "name": user.username,
        "email": user.email,
        "created_at": None,
        "data_protection_level": None,
        "migration_status": None,
    }


# -- integrations ----------------------------------------------------------------
#
# Settings reads/writes per-app connection state on /v1/integrations/{app_key}
# and the task-router + context page read the whole map via
# /v1/task-integrations and /v1/integrations. Stored as app_doc kind
# "integration" with doc_id = app_key.


def _integration_docs(db: Session, user: User) -> Dict[str, Dict[str, Any]]:
    rows = db.execute(text(
        "SELECT doc_id, body FROM app_doc WHERE user_id = :u AND kind = 'integration'"),
        {"u": user.userId}).fetchall()
    out: Dict[str, Dict[str, Any]] = {}
    for doc_id, body in rows:
        try:
            doc = json.loads(body)
        except (TypeError, ValueError):
            continue
        if isinstance(doc, dict):
            doc.setdefault("app_key", doc_id)
            doc.setdefault("connected", True)
            out[doc_id] = doc
    return out


@router.get("/integrations")
async def list_integrations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"integrations": _integration_docs(db, user)}


@router.get("/integrations/{app_key}")
async def integration_state(app_key: str, user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    doc = _integration_docs(db, user).get(app_key)
    if doc is None:
        return {"app_key": app_key, "connected": False, "read_selection_configured": False}
    doc.setdefault("connected", True)
    doc.setdefault("read_selection_configured", False)
    return doc


@router.put("/integrations/{app_key}")
async def save_integration(app_key: str, payload: Dict[str, Any] = Body(default={}),
                           user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    doc = dict(payload) if isinstance(payload, dict) else {}
    doc["id"] = app_key
    doc["app_key"] = app_key
    doc["connected"] = bool(doc.get("connected", True))
    doc["connected_at"] = _now()
    _put(db, user, "integration", doc)
    return {"app_key": app_key, "connected": doc["connected"]}


@router.delete("/integrations/{app_key}")
async def delete_integration(app_key: str, user: User = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    _delete(db, user, "integration", app_key)
    return {"status": "ok"}


@router.get("/task-integrations")
async def task_integrations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    default = _integration_docs(db, user)
    return {"integrations": default, "default_app": None}


# -- file-server endpoints ------------------------------------------------------
#
# The browse-all Files page lets devices (desktop, future nodes) publish a
# token-gated LAN file-server URL so the phone can reach them directly.
# Desktop PUTs {name, url, token} on startup; the app GETs the list and
# talks to each URL with the published token. Stored as app_doc kind
# "files_endpoint" with doc_id = name.


@root_router.get("/v2/files/endpoints")
async def list_file_endpoints(user: User = Depends(get_current_user),
                              db: Session = Depends(get_db)):
    rows = db.execute(text(
        "SELECT body FROM app_doc WHERE user_id = :u AND kind = 'files_endpoint'"),
        {"u": user.userId}).fetchall()
    endpoints = []
    for (body,) in rows:
        try:
            doc = json.loads(body)
        except (TypeError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get("url"):
            endpoints.append(doc)
    return {"endpoints": endpoints}


@root_router.put("/v2/files/endpoints")
async def put_file_endpoint(payload: Dict[str, Any] = Body(default={}),
                            user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    name = str(payload.get("name") or "").strip()
    url = str(payload.get("url") or "").strip()
    if not name or not url:
        raise HTTPException(400, "name and url required")
    doc = {
        "id": name,
        "name": name,
        "url": url,
        "token": str(payload.get("token") or ""),
        "label": str(payload.get("label") or name),
        "updated_at": _now(),
    }
    _put(db, user, "files_endpoint", doc)
    return {"ok": True, "name": name}


@root_router.delete("/v2/files/endpoints/{name}")
async def delete_file_endpoint(name: str, user: User = Depends(get_current_user),
                               db: Session = Depends(get_db)):
    _delete(db, user, "files_endpoint", name)
    return {"ok": True}
