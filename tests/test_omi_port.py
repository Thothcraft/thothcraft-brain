"""OMI-F4/F5 port: deterministic structuring, D6 typed changes, retrieval."""
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from server.auth import get_current_user
from server.db import Base, User, get_db
from server.omi_port import extract
from server.v1.app_compat import root_router, router as app_router

SEGMENTS = [
    {"text": "Remind me to send the lab report to Dr. Lee by Friday.",
     "speaker": "SPEAKER_0", "is_user": True, "start": 0.0, "end": 3.2},
    {"text": "Also I prefer oat milk in my coffee.",
     "speaker": "SPEAKER_0", "is_user": True, "start": 3.4, "end": 5.6},
]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    tmp = Path(tempfile.mkdtemp()) / 'app.db'
    engine = create_engine(f'sqlite:///{tmp}', poolclass=NullPool)
    Base.metadata.create_all(engine)
    with engine.begin() as c:
        c.execute(text("CREATE TABLE app_doc (user_id INTEGER NOT NULL, kind VARCHAR(32) NOT NULL, "
                       "doc_id VARCHAR(64) NOT NULL, body TEXT NOT NULL, "
                       "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                       "PRIMARY KEY (user_id, kind, doc_id))"))
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        s.add(User(userId=1, username='ana', hashed_password='x', role=0, plan='free'))
        s.commit()
    app = FastAPI()
    app.include_router(app_router, prefix='/v1')
    app.include_router(root_router)

    def _db():
        with factory() as s:
            yield s

    def _user():
        with factory() as s:
            return s.get(User, 1)

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _user
    return TestClient(app)


def test_structure_deterministic_lane():
    structured = extract.structure_from_segments(SEGMENTS, user_name='ana')
    assert structured["title"]
    assert structured["overview"]
    assert any("report" in a["description"].lower()
               for a in structured["action_items"])
    assert structured["title_provenance"] == "server_minimum"


def test_extract_memories_heuristic():
    mems = extract.extract_memories(SEGMENTS, user_name='ana')
    assert any("oat milk" in m["content"].lower() for m in mems)
    assert all(m["category"] in ("system", "interesting") for m in mems)


def test_retrieve_snippets_ranks_overlap():
    docs = [("conversation", {"transcript_segments": [
                {"text": "The router password for the lab is stored with Priya."}],
             "structured": {"overview": ""}}),
            ("memory", {"content": "ana likes hiking"})]
    hits = extract.retrieve_snippets(docs, "Who has the lab router password?")
    assert hits and "priya" in hits[0].lower()


def test_from_segments_full_flow_and_undo_redo(client):
    r = client.post('/v1/conversations/from-segments',
                    json={"transcript_segments": SEGMENTS, "source": "test"})
    assert r.status_code in (200, 201), r.text
    conv = r.json()
    assert conv["structured"]["title"] and conv["structured"]["overview"]

    convs = client.get('/v1/conversations').json()
    assert convs and convs[0]["id"] == conv["id"]

    memories = client.get('/v3/memories').json()
    assert memories and "oat milk" in memories[0]["content"].lower()
    assert memories[0]["uid"] == "1" and memories[0]["updated_at"]

    items = client.get('/v1/action-items').json()["action_items"]
    assert any("report" in i["description"].lower() for i in items)

    changes = client.get('/v1/review/changes').json()["changes"]
    assert changes and "oat milk" in str(changes).lower()
    change_id = changes[0]["id"]

    r = client.post(f'/v1/review/changes/{change_id}/undo')
    assert r.status_code == 200 and r.json()["state"] == "undone"
    assert not any("oat milk" in m.get("content", "").lower()
                   for m in client.get('/v3/memories').json())

    r = client.post(f'/v1/review/changes/{change_id}/redo')
    assert r.status_code == 200 and r.json()["state"] == "applied"
    assert any("oat milk" in m.get("content", "").lower()
               for m in client.get('/v3/memories').json())


def test_from_segments_rejects_empty(client):
    r = client.post('/v1/conversations/from-segments',
                    json={"transcript_segments": [], "source": "test"})
    assert r.status_code == 422


def test_chat_sse_grounds_on_stored_records(client):
    client.post('/v1/conversations/from-segments',
                json={"source": "test", "transcript_segments": [
                    {"text": "The router password for the lab is stored with Priya.",
                     "speaker": "SPEAKER_0", "is_user": True, "start": 0, "end": 3}]})
    r = client.post('/v2/messages', json={"text": "Who has the lab router password?"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "data:" in r.text and "done:" in r.text
    assert "priya" in r.text.lower()

    sessions = client.get('/v2/chat-sessions').json()
    assert sessions and sessions[0]["id"] == "main"
