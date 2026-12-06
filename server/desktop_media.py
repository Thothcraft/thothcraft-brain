"""Serve the desktop apps' capture and speech contracts using local models."""

import asyncio
import io
import uuid
import wave
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from server.auth import get_current_user
from server.db import SessionLocal, User, get_db
from server.local_media import synthesize_mp3, transcribe_segments
from server.v1.app_compat import _local_owner, _now, _put

router = APIRouter(tags=["desktop-media"])
MAX_AUDIO = 8 * 1024 * 1024


def local_owner(user: User = Depends(get_current_user)) -> User:
    if not _local_owner(user):
        raise HTTPException(403, "This account is not enrolled for local media")
    return user


def wav_pcm(body, rate, channels):
    if not 8_000 <= rate <= 48_000 or channels not in (1, 2) or len(body) % (channels * 2):
        raise HTTPException(422, "Unsupported PCM audio format")
    result = io.BytesIO()
    with wave.open(result, "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(body)
    return result.getvalue()


def wire_segments(audio, offset=0):
    return [{
        "id": str(uuid.uuid4()), "speaker": "SPEAKER_00", "start": segment.start + offset,
        "end": segment.end + offset, "text": segment.text.strip(), "is_user": False,
        "person_id": None, "speech_profile_processed": False,
    } for segment in transcribe_segments(audio)]


@router.post("/v2/voice-message/transcribe")
async def transcribe(request: Request, _user: User = Depends(local_owner)):
    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        async with request.form(max_files=1, max_fields=4) as form:
            file = form.get("file")
            if not hasattr(file, "read"):
                raise HTTPException(400, "An audio file is required")
            audio = await file.read(MAX_AUDIO + 1)
    else:
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_AUDIO:
                raise HTTPException(413, "Audio is too large")
            data.extend(chunk)
        try:
            rate = int(request.query_params.get("sample_rate", "16000"))
            channels = int(request.query_params.get("channels", "1"))
        except ValueError:
            raise HTTPException(422, "Unsupported PCM audio format") from None
        audio = wav_pcm(data, rate, channels) if data else b""
    if not audio:
        raise HTTPException(400, "Audio is empty")
    if len(audio) > MAX_AUDIO:
        raise HTTPException(413, "Audio is too large")
    try:
        result = await asyncio.to_thread(wire_segments, audio)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "Cannot decode audio") from None
    return {"transcript": " ".join(segment["text"] for segment in result)}


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4_000)


@router.post("/v1/tts/synthesize")
def read_aloud(request: SpeechRequest, _user: User = Depends(local_owner)):
    return Response(synthesize_mp3(request.text), media_type="audio/mpeg", headers={"Cache-Control": "no-store"})


class CapturedConversation(BaseModel):
    started_at: datetime | None = None
    finished_at: datetime | None = None
    transcript_segments: list[dict] = Field(min_length=1, max_length=500)
    client_session_id: str | None = Field(default=None, max_length=200)


def record(db, user, identity, started, finished, segments):
    return _put(db, user, "conversation", {
        "id": identity, "source": "device_sync", "started_at": started,
        "finished_at": finished, "status": "completed", "transcript_segments": segments,
        "structured": {
            "title": "Desktop recording", "overview": " ".join(segment.get("text", "") for segment in segments)[:400],
            "category": "other", "emoji": "", "action_items": [], "events": [],
        },
    })


@router.post("/v1/conversations/from-segments")
def capture_conversation(
    capture: CapturedConversation, user: User = Depends(local_owner), db: Session = Depends(get_db),
):
    identity = str(uuid.uuid5(uuid.NAMESPACE_URL, f"desktop:{user.userId}:{capture.client_session_id}")) \
        if capture.client_session_id else str(uuid.uuid4())
    return record(db, user, identity, capture.started_at.isoformat() if capture.started_at else _now(),
                  capture.finished_at.isoformat() if capture.finished_at else _now(), capture.transcript_segments)


@router.websocket("/v2/voice-message/transcribe-stream")
@router.websocket("/v4/listen")
async def listen(websocket: WebSocket, sample_rate: int = 16_000, channels: int = 1):
    scheme, _, token = websocket.headers.get("authorization", "").partition(" ")
    conversation = websocket.url.path == "/v4/listen"
    if scheme.lower() != "bearer" or not token or not 8_000 <= sample_rate <= 48_000 or channels not in (1, 2):
        await websocket.close(code=1008)
        return

    def authenticate():
        with SessionLocal() as db:
            user = local_owner(get_current_user(websocket, token, db))
            return user.userId

    try:
        uid = await asyncio.to_thread(authenticate)
    except HTTPException:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    identity = str(uuid.uuid4())
    started = _now()
    byte_rate = sample_rate * channels * 2
    chunk_size = byte_rate * 5
    elapsed = 0.0
    buffer = bytearray()
    saved_segments = []

    def persist():
        with SessionLocal() as db:
            record(db, db.get(User, uid), identity, started, _now(), saved_segments)

    async def flush(count, send=True):
        nonlocal elapsed
        count -= count % (channels * 2)
        if not count:
            return
        segments = await asyncio.to_thread(wire_segments, wav_pcm(bytes(buffer[:count]), sample_rate, channels), elapsed)
        del buffer[:count]
        elapsed += count / byte_rate
        if segments and conversation:
            saved_segments.extend(segments)
            await asyncio.to_thread(persist)
        if segments and send:
            await websocket.send_json(segments)

    try:
        while elapsed < 3_600:
            try:
                message = await asyncio.wait_for(websocket.receive(), timeout=10)
            except TimeoutError:
                await websocket.send_text("ping")
                continue
            if message["type"] == "websocket.disconnect":
                if conversation:
                    await flush(len(buffer), send=False)
                return
            if audio := message.get("bytes"):
                if len(buffer) + len(audio) > MAX_AUDIO:
                    await websocket.close(code=1009)
                    return
                buffer.extend(audio)
                while len(buffer) >= chunk_size:
                    await flush(chunk_size)
            if message.get("text") == "finalize":
                await flush(len(buffer))
        await websocket.close(code=1000)
    except Exception:
        if websocket.client_state.name == "CONNECTED":
            await websocket.send_json({"type": "service_status", "status": "stt_failed"})
            await websocket.close(code=1011)
