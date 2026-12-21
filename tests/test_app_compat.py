"""App home-tab surface: conversations/memories/action items/language."""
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
from server.v1 import router as v1_router
from server.v1.app_compat import root_router


@pytest.fixture
def client():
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
        s.add_all([User(userId=1, username='a', hashed_password='x', role=0, plan='free'),
                   User(userId=2, username='b', hashed_password='x', role=0, plan='free')])
        s.commit()
    state = {'uid': 1}
    app = FastAPI()
    app.include_router(v1_router, prefix='/v1')
    app.include_router(root_router)

    def _db():
        with factory() as s:
            yield s

    def _user():
        with factory() as s:
            return s.get(User, state['uid'])

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _user
    c = TestClient(app)
    c.state = state
    return c


def test_empty_home_tabs_have_app_shapes(client):
    assert client.get('/v1/conversations?limit=50&offset=0&statuses=').json() == []
    assert client.get('/v3/memories').json() == []
    assert client.get('/v1/folders').json() == []
    assert client.get('/v1/users/people').json() == []
    assert client.get('/v1/action-items').json() == {'action_items': [], 'has_more': False}


def test_conversation_roundtrip_is_per_user(client):
    created = client.post('/v1/conversations', json={'source': 'room1'}).json()
    cid = created['id']
    assert client.get(f'/v1/conversations/{cid}').json()['source'] == 'room1'
    assert [c['id'] for c in client.get('/v1/conversations').json()] == [cid]
    client.state['uid'] = 2
    assert client.get('/v1/conversations').json() == []
    assert client.get(f'/v1/conversations/{cid}').status_code == 404
    client.state['uid'] = 1
    client.delete(f'/v1/conversations/{cid}')
    assert client.get('/v1/conversations').json() == []


def test_language_set_and_read(client):
    assert client.get('/v1/users/language').json() == {'language': None}
    r = client.patch('/v1/users/language', json={'language': 'en'})
    assert r.json() == {'status': 'ok', 'single_language_mode': False}
    assert client.get('/v1/users/language').json() == {'language': 'en'}
    assert client.patch('/v1/users/language', json={'language': 'xx'}).status_code == 422


def test_activity_timeline_merges_devices(client):
    r = client.post('/v1/activity', json={'events': [
        {'ts': '2026-11-25T10:00:00Z', 'device': 'desktop', 'kind': 'digital', 'label': 'VS Code'},
        {'ts': '2026-11-25T10:05:00Z', 'device': 'watch', 'kind': 'physical', 'label': 'sitting'},
        {'device': 'phone'},  # no label -> dropped
    ]})
    assert r.json()['stored'] == 2
    events = client.get('/v1/activity').json()['events']
    assert [e['label'] for e in events] == ['sitting', 'VS Code']
    assert {e['device'] for e in events} == {'desktop', 'watch'}


def test_local_task_runs_only_for_enrolled_owner(client, monkeypatch):
    from server.v1 import local_tasks

    monkeypatch.setenv('BRAIN_PROFILE', 'edge')
    monkeypatch.setenv('THOTH_LOCAL_OWNER_ID', '1')
    payload = {'prompt': 'Summarize the file', 'inputs': [{'name': 'note.txt', 'text': 'Notes'}]}

    def schedule(user, task):
        assert user.userId == 1
        assert task.inputs[0].text == 'Notes'
        return {'task_id': 'task-1', 'state': 'queued'}

    monkeypatch.setattr(local_tasks, 'schedule_user_task', schedule)
    assert client.post('/v1/local-tasks/run', json=payload).json()['task_id'] == 'task-1'

    client.state['uid'] = 2
    assert client.post('/v1/local-tasks/run', json=payload).status_code == 404
    client.state['uid'] = 1
    monkeypatch.setenv('BRAIN_PROFILE', 'cloud')
    assert client.post('/v1/local-tasks/run', json=payload).status_code == 404


def test_local_chat_attachment_is_owned_and_used_by_ask(client, monkeypatch, tmp_path):
    from contextlib import asynccontextmanager
    from server.thoth import inference, runtime
    from server.thoth.runtime import Runtime

    monkeypatch.setenv("BRAIN_PROFILE", "edge")
    monkeypatch.setenv("THOTH_LOCAL_OWNER_ID", "1")
    monkeypatch.delenv("THOTH_LOCAL_OWNER_FIREBASE_UID", raising=False)

    @asynccontextmanager
    async def lifespan(_):
        rt = Runtime(1, tmp_path)
        monkeypatch.setattr(runtime, "_current", rt)
        try:
            yield
        finally:
            await rt.close()

    client.app.router.lifespan_context = lifespan
    seen = []
    async def complete(messages):
        seen.extend(messages)
        yield "Seven"

    monkeypatch.setattr(inference, "stream", complete)
    with client:
        response = client.post("/v2/files", files={"files": ("inventory.txt", b"Seven blue mugs", "text/plain")})
        assert response.status_code == 200
        file_id = response.json()[0]["id"]
        assert "text" not in response.json()[0]
        answer = client.post("/v2/messages", json={"text": "What does this say?", "file_ids": [file_id]})
        assert answer.status_code == 200
        assert "done:" in answer.text and "Seven" in answer.text
        assert any("Seven blue mugs" in message["content"] for message in seen)

        client.state["uid"] = 2
        assert client.post("/v2/files", files={"files": ("private.txt", b"private", "text/plain")}).status_code == 404
        assert client.post("/v2/messages", json={"text": "Read another user's file", "file_ids": [file_id]}).status_code == 403
