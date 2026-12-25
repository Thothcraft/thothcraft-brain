"""Short-lived owner tickets. Audio stays in memory, never in the capture or event stores."""
import asyncio
import base64
import io
import json
import re
import secrets
import time
import uuid
import wave
from fastapi import HTTPException, WebSocketDisconnect
from .conversation import Turn

MAX_PCM = 16000 * 2 * 60


def transcribe(audio):
    from server.local_media import transcribe_segments
    return " ".join(s.text.strip() for s in transcribe_segments(audio, maximum_seconds=60))


def wav(pcm):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", ""))
        output.writeframes(pcm)
    return buffer.getvalue()


def issue(rt, source, scopes=()):
    now = time.monotonic()
    rt.tickets = {k: v for k, v in rt.tickets.items() if v[0] > now}
    if len(rt.tickets) >= 32 or len(rt.sessions) >= 6:
        raise HTTPException(429, "Too many voice sessions")
    ticket = secrets.token_urlsafe(32)
    rt.tickets[ticket] = (now + 30, source, scopes)
    return {"ticket": ticket, "path": "/v1/thoth/voice/stream", "expires_in": 30,
            "thread_id": "main", "format": "pcm_s16le", "sample_rate": 16000,
            "interruptible": rt.store.persona().interruption}


class Session:
    def __init__(self, ws, rt, source, scopes=()):
        self.scopes = scopes
        self.ws, self.rt, self.source = ws, rt, source
        self.buffer = bytearray()
        self.turn_id = None
        self.partial = self.reply = None
        self.next_partial = 32000
        self.send_lock = asyncio.Lock()

    async def send(self, kind, **payload):
        async with self.send_lock:
            await self.ws.send_json({"type": kind, "turn_id": self.turn_id, "thread_id": "main", **payload})

    async def stop(self, notify=True):
        pending = [task for task in (self.partial, self.reply) if task and not task.done()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if self.turn_id in self.rt.conversation.active:
            self.rt.conversation.interrupt(self.turn_id)
        self.buffer.clear()
        self.next_partial = 32000
        if notify:
            await self.send("speech.stop")
        self.turn_id = None

    async def preview(self, data):
        try:
            from server.local_media import transcribe_segments
            segments = await asyncio.to_thread(transcribe_segments, wav(data), maximum_seconds=5, preview=True)
            partial = " ".join(s.text.strip() for s in segments)
            if partial:
                await self.send("transcript.partial", text=partial)
        except Exception:
            pass  # The committed buffer still gets final recognition.

    async def speak(self, phrase):
        from server.local_media import synthesize
        for pos in range(0, len(phrase), 350):
            data = await asyncio.to_thread(synthesize, phrase[pos:pos+350],
                                           voice=self.rt.store.persona().voice)
            await self.send("audio", wav=base64.b64encode(data).decode())

    async def respond(self, data):
        try:
            text = await asyncio.to_thread(transcribe, wav(data))
            await self.send("transcript.final", text=text)
            if not text:
                await self.send("silence")
                return
            self.rt.last_source = self.source.split(":")[0]
            turn = Turn(text=text, turn_id=self.turn_id, source=self.source)
            from .live_reference import reference
            live = await reference(self.rt, text, self) if self.source != "minecraft" else {}
            self.rt.conversation.submit(turn, evidence=live, spoken=True)
            phrase = ""
            async for event in self.rt.events.stream(0, self.turn_id):
                if not event:
                    continue
                kind, payload = event["type"], event["data"]
                if kind == "turn.delta":
                    phrase += payload["text"]
                    await self.send(kind, seq=event["seq"], **payload)
                    if re.search(r"[.!?。؟]\s*$", phrase) or len(phrase) > 180:
                        await self.speak(phrase)
                        phrase = ""
                elif kind == "turn.done":
                    if phrase.strip():
                        await self.speak(phrase)
                    await self.send(kind, seq=event["seq"], **payload)
                elif kind in ("turn.error", "turn.interrupted"):
                    await self.send(kind, seq=event["seq"])
        except Exception:
            await self.send("voice.error")

    async def receive(self):
        await self.send("ready")
        while True:
            frame = await asyncio.wait_for(self.ws.receive(), timeout=125)
            if frame["type"] == "websocket.disconnect":
                return
            data = frame.get("bytes")
            if data is not None:
                if len(data) % 2 or len(data) > 65536 or len(data) + len(self.buffer) > MAX_PCM:
                    await self.ws.close(code=1009)
                    return
                if self.reply and not self.reply.done():
                    continue
                if not self.buffer:
                    self.turn_id = uuid.uuid4().hex
                self.buffer.extend(data)
                if len(self.buffer) >= self.next_partial and (not self.partial or self.partial.done()):
                    self.next_partial = len(self.buffer) + 160000
                    self.partial = asyncio.create_task(self.preview(bytes(self.buffer[-160000:])))
                continue
            if not frame.get("text") or len(frame["text"]) > 2048:
                await self.ws.close(code=1003)
                return
            command = json.loads(frame["text"])["type"]
            if command == "interrupt":
                await self.stop()
            elif command == "commit" and self.buffer:
                if self.partial:
                    self.partial.cancel()
                self.reply = asyncio.create_task(self.respond(bytes(self.buffer)))
                self.buffer.clear()
                self.next_partial = 32000
            elif command == "close":
                return


async def connect(ws, rt):
    await ws.accept()
    session = None
    key = uuid.uuid4().hex
    try:
        hello = await asyncio.wait_for(ws.receive_json(), 5)
        record = rt.tickets.pop(hello.get("ticket"), None)
        if not record or record[0] < time.monotonic() or len(rt.sessions) >= 6:
            await ws.close(code=1008)
            return
        session = rt.sessions[key] = Session(ws, rt, record[1], record[2])
        await asyncio.wait_for(session.receive(), 1800)
    except (WebSocketDisconnect, asyncio.TimeoutError, KeyError, ValueError, TypeError, AttributeError):
        pass
    finally:
        if session:
            rt.sessions.pop(key, None)
            await session.stop(notify=False)
            try:
                await ws.close()
            except (WebSocketDisconnect, RuntimeError):
                pass
