import asyncio
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from server.thoth import cognition, inference, voice
from server.thoth.conversation import Turn
from server.thoth.runtime import Runtime
from server.thoth.working_context import WorkingContext


@pytest.mark.asyncio
async def test_one_thread_replay_restart_and_idempotency(tmp_path, monkeypatch):
    seen = []
    async def respond(messages):
        seen.append(messages)
        yield "first "
        yield "answer"
    monkeypatch.setattr(inference, "stream", respond)
    rt = Runtime(7, tmp_path)
    turn = Turn(turn_id="desktop-1", source="desktop", text="Hello")
    assert rt.conversation.submit(turn)["status"] == "queued"
    assert rt.conversation.submit(turn.model_copy(update={"source": "mobile"}))["duplicate"]
    assert await rt.conversation.wait(turn.turn_id) == "first answer"
    assert rt.conversation.submit(Turn(turn_id="mobile-2", source="mobile", text="Continue"))["status"] == "queued"
    await rt.conversation.wait("mobile-2")
    assert any(m["content"] == "Hello" for m in seen[1])
    events = rt.events.read(0)
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(set(seqs))
    assert [e["source"] for e in events if e["type"] == "turn.accepted"] == ["desktop", "mobile"]
    await rt.close()
    rt = Runtime(7, tmp_path)
    assert rt.conversation.submit(turn)["duplicate"]
    assert await rt.conversation.wait(turn.turn_id) == "first answer"
    with pytest.raises(HTTPException) as exc:
        rt.conversation.submit(turn.model_copy(update={"text": "Different"}))
    assert exc.value.status_code == 409
    assert rt.events.cursor == seqs[-1]
    assert len(rt.store.turns()) == 2
    await rt.close()


@pytest.mark.asyncio
async def test_interrupt_queued_and_active(tmp_path, monkeypatch):
    async def slow(_):
        yield "partial"
        await asyncio.sleep(30)
    monkeypatch.setattr(inference, "stream", slow)
    rt = Runtime(7, tmp_path)
    for id in ("one", "two"):
        rt.conversation.submit(Turn(turn_id=id, text=id))
    await asyncio.sleep(0)
    assert rt.conversation.interrupt("one")["cancelled"]
    assert rt.conversation.interrupt("two")["cancelled"]
    await asyncio.sleep(0)
    assert {r["status"] for r in rt.store.turns()} == {"interrupted"}
    for key in ("one", "two"):
        assert len([e for e in rt.events.read(0,key) if e["type"] == "turn.interrupted"]) == 1
    await rt.close()


@pytest.mark.asyncio
async def test_cognition_versions_and_bounded_autonomy(tmp_path, monkeypatch):
    monkeypatch.setattr(cognition, "collect", lambda *args: [
        {"id":"note:1", "kind":"note", "source":"brain", "content":"Localization calibration"}])
    monkeypatch.setattr(cognition, "update_map", lambda *args: "map")
    evidence_batches = []
    def summarize(data):
        evidence_batches.append(data["events"])
        return {"current_situation": {"activity":"research"}, "evidence_references":["note:1","fake"],
                "proposed_actions":[{"plugin":"coding","prompt":"do work"},
                                    {"plugin":"timeline","prompt":"summarize"}]}
    monkeypatch.setattr(cognition, "synthesize", summarize)
    rt = Runtime(1, tmp_path)
    persona = rt.store.persona().model_copy(update={"autonomy":["timeline"]})
    rt.store.put("persona", persona.model_dump())
    first = await cognition.cycle(rt, {"periodic"})
    assert first.revision == 1 and first.evidence_references == ["note:1"]
    await asyncio.gather(*rt.scheduler.jobs)
    assert [r["plugin"] for r in rt.store.runs()] == ["timeline"]
    second = await cognition.cycle(rt, {"periodic"})
    assert second.revision == 2
    assert not any(e["id"] == "note:1" for e in evidence_batches[1])
    rt.store.put("persona", persona.model_copy(update={"memory_read":False}).model_dump())
    assert await cognition.cycle(rt, {"periodic"}) is None
    assert rt.store.context().current_situation == {}
    await rt.close()


@pytest.mark.asyncio
async def test_read_only_memory_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(cognition, "collect", lambda *args: [])
    monkeypatch.setattr(cognition, "synthesize", lambda data: {"current_situation": {"a":"b"}})
    rt = Runtime(1, tmp_path)
    rt.store.put("persona", rt.store.persona().model_copy(update={"memory_write":False}).model_dump())
    assert (await cognition.cycle(rt, {"periodic"})).current_situation == {"a":"b"}
    assert rt.store.context().revision == 0
    assert rt.scheduler.enqueue("coding", "exfiltrate", "brain", automatic=True) is None
    await rt.close()


@pytest.mark.asyncio
async def test_recovery_never_replays_external_work(tmp_path):
    rt = Runtime(1,tmp_path)
    rt.store.db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)", ("r","sdk","coding","explicit","running","",0,"key"))
    rt.store.db.execute("INSERT INTO turns VALUES(?,?,?,?,?,?,?)", ("t","mobile","hello","","streaming",0,"hash"))
    await rt.close()
    rt = Runtime(1,tmp_path)
    rt.conversation.recover()
    rt.scheduler.recover()
    assert rt.store.runs()[0]["status"] == "interrupted"
    assert rt.store.turns()[0]["status"] == "interrupted"
    assert not rt.scheduler.jobs
    await rt.close()


@pytest.mark.asyncio
async def test_voice_ticket_and_shared_conversation(tmp_path, monkeypatch):
    rt = Runtime(1,tmp_path)
    issued = voice.issue(rt,"mobile:pinebuds")
    assert issued["thread_id"] == "main" and issued["format"] == "pcm_s16le"
    assert rt.tickets[issued["ticket"]][1] == "mobile:pinebuds"
    monkeypatch.setattr(voice, "transcribe", lambda raw: "Wearable message")
    async def response(_):
        yield "hello."
    monkeypatch.setattr(inference,"stream",response)
    frames = []
    async def send_json(event):
        frames.append(event)
    session = voice.Session(SimpleNamespace(send_json=send_json),rt,"mobile:pinebuds")
    session.turn_id = "voice1"
    async def speak(phrase):
        frames.append({"type":"audio", "text":phrase})
    monkeypatch.setattr(session,"speak",speak)
    await session.respond(b"\0\0"*3200)
    assert [frame["type"] for frame in frames] == ["transcript.final","turn.delta","audio","turn.done"]
    assert rt.store.turns()[0]["source"] == "mobile:pinebuds"
    await rt.close()


def test_inference_does_not_allow_hosted_fallback(monkeypatch):
    monkeypatch.setenv("THOTH_REASON_URL","https://api.openai.com/v1")
    with pytest.raises(ValueError):
        inference.endpoint(True)
    monkeypatch.setenv("THOTH_REASON_URL","http://127.0.0.1:11434/v1")
    assert inference.endpoint(True).endswith("/v1/chat/completions")


def test_scoped_gateway_http_and_websocket(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from server import auth
    from server.thoth import gateway, runtime

    monkeypatch.setenv("THOTH_LOCAL_OWNER_ID", "1")
    monkeypatch.delenv("THOTH_LOCAL_OWNER_FIREBASE_UID", raising=False)
    monkeypatch.setenv("BRAIN_PROFILE", "edge")
    rt = Runtime(1, tmp_path)
    monkeypatch.setattr(runtime, "_current", rt)
    async def response(_):
        yield "shared"
    monkeypatch.setattr(inference, "stream", response)
    app = FastAPI()
    app.include_router(gateway.router)
    principal = SimpleNamespace(userId=1, scopes=["thoth:read", "thoth:chat"])
    app.dependency_overrides[auth.get_current_user] = lambda: principal
    # TestClient's loop owns this SQLite test ledger.
    # SQLite normally enforces one owning thread; open it on the ASGI loop.
    rt.store.db.close()
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def lifecycle(_):
        fresh = Runtime(1, tmp_path)
        monkeypatch.setattr(runtime, "_current", fresh)
        yield
        await fresh.close()
    app.router.lifespan_context = lifecycle
    with TestClient(app) as client:
        assert client.get("/v1/thoth/state").status_code == 200
        assert client.put("/v1/thoth/persona", json={}).status_code == 403
        assert client.post("/v1/thoth/runs", json={"prompt":"work"}).status_code == 403
        accepted = client.post("/v1/thoth/turns", json={
            "turn_id":"multi-1","source":"desktop","text":"Hello"}).json()
        assert accepted["turn_id"] == "multi-1"
        events = client.get("/v1/thoth/events?turn_id=multi-1&poll=true").json()["events"]
        assert events[0]["type"] == "turn.accepted"
        for _ in range(20):
            state = client.get("/v1/thoth/state").json()
            if state["turns"][0]["status"] == "done":
                break
        assert state["turns"][0]["answer"] == "shared"
        assert client.post("/v1/thoth/turns", json={
            "turn_id":"multi-1","source":"browser","text":"Hello"}).json()["duplicate"]
        ticket = client.post("/v1/thoth/voice/session", json={"source":"mobile:pinebuds"}).json()["ticket"]
        with client.websocket_connect("/v1/thoth/voice/stream") as sock:
            sock.send_json({"ticket":ticket})
            assert sock.receive_json()["type"] == "ready"
            sock.send_json({"type":"close"})
        principal.userId = 2
        assert client.get("/v1/thoth/state").status_code == 403
