from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from server.thoth import companion
from server.thoth.runtime import Runtime


async def call(rt, action, key="desktop1", **data):
    return await companion.dispatch(rt, companion.Client(device_id=key, action=action, data=data))


async def sync(rt, key="desktop1", action="sync"):
    return await call(rt, action, key, kind="pc" if key.startswith("desktop") else "phone",
                      name=key, connected=[] if key.startswith("desktop") else ["watch", "necklace", "earbuds"])


@pytest.mark.asyncio
async def test_devices_persist_and_cannot_silently_rejoin(tmp_path):
    rt = Runtime(1, tmp_path)
    for key in ("desktop1", "desktop2", "myphone1", "myphone2"):
        state = await sync(rt, key)
    assert len(state["devices"]) == 4
    await call(rt, "rename", id="myphone1", name="Private")
    await call(rt, "alerts", id="myphone1", enabled=False)
    await call(rt, "handoff", id="myphone1")
    assert (await sync(rt, "myphone1"))["handoff"]["from"] == "desktop1"
    await call(rt, "watch", face=2, color="#124DEF", apps=36, tasks=False)
    with pytest.raises(HTTPException):
        await call(rt, "watch", apps=64)
    await call(rt, "remove", id="myphone2")
    await rt.close()
    rt = Runtime(1, tmp_path)
    assert (await sync(rt, "myphone2")) == {"removed": True}
    state = await sync(rt, "myphone2", "join")
    device = next(d for d in state["devices"] if d["id"] == "myphone1")
    assert "earbuds" in device["connected"] and not device["alerts"]
    assert device["name"] == "Private" and state["watch"]["apps"] == 36
    await rt.close()


@pytest.mark.asyncio
async def test_training_is_previewed_then_approved_and_verified(tmp_path, monkeypatch):
    rt = Runtime(1, tmp_path)
    await sync(rt)
    commands = []

    async def fake_room(op):
        commands.append(op)
        return {"power": op["value"]}

    monkeypatch.setattr(companion, "room", fake_room)
    lesson = dict(name="Desk", blocks=[
        dict(template="room.switch", params=dict(endpoint="1122334455667788:1", power=p))
        for p in ("on", "off")])
    preview = await call(rt, "preview", **lesson)
    assert preview["steps"][1]["needs"] == [preview["steps"][0]["id"]]
    with pytest.raises(HTTPException):
        await call(rt, "save", **lesson, digest="stale")
    await call(rt, "save", **lesson, digest=preview["digest"])
    await call(rt, "chat", text="Run desk", turn_id="hello")
    assert "review" in await rt.conversation.wait("hello")
    state = await sync(rt)
    assert state["tasks"][0]["status"] == "pending_approval" and not commands
    task = state["tasks"][0]["id"]
    rt.tasks.control(task, "launch")
    await rt.tasks.workers[task]
    assert [c["value"] for c in commands] == [True, False]
    assert rt.tasks.task(task)["status"] == "done"
    await call(rt, "forget", name="Desk")
    assert (await sync(rt))["lessons"] == []
    with pytest.raises(HTTPException):
        await call(rt, "preview", name="x", blocks=[{"template":"shell","params":{}}])
    await rt.close()


@pytest.mark.asyncio
async def test_quiet_hours_and_history(tmp_path):
    rt = Runtime(1, tmp_path)
    await sync(rt)
    await call(rt, "dream", enabled=True, zone="America/Toronto", start=22, end=7)
    clock = datetime(2040, 1, 1, 8, tzinfo=timezone.utc).timestamp()
    companion.check_due(rt, clock)
    assert "cue" not in rt.store.get("dream")
    companion.check_due(rt, clock+4*3600)
    companion.check_due(rt, clock+4*3600+30)
    assert len([e for e in rt.events.read() if e["type"]=="practice.due"]) == 1
    await call(rt, "practice", result="changed")
    assert (await sync(rt))["history"][0]["result"] == "changed"
    with pytest.raises(HTTPException):
        await call(rt, "dream", zone="no/such/zone")
    await rt.close()


@pytest.mark.asyncio
async def test_reject_insecure_room_and_bad_level(monkeypatch):
    monkeypatch.setenv("THOTH_ROOM_NODE_URL", "http://outside.example")
    monkeypatch.setenv("THOTH_ROOM_NODE_TOKEN", "private")
    with pytest.raises(HTTPException) as err:
        await companion.room({"action": "list"})
    assert err.value.status_code == 503
    with pytest.raises(HTTPException) as err:
        await companion.room({"action": "level", "id":"1122334455667788:1", "value":True})
    assert err.value.status_code == 422


@pytest.mark.asyncio
async def test_google_grant_bound_to_starting_device(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from server.thoth import google

    rt = Runtime(1, tmp_path)
    await sync(rt)
    await sync(rt, "myphone1")
    monkeypatch.setattr(google, "exchange", lambda code: {"email": "demo@example.org", "refresh_token": "hidden"})
    start = await call(rt, "google_start")
    state = parse_qs(urlsplit(start["url"]).query)["state"][0]
    result = google.REDIRECT + "?code=sample&state=" + state
    with pytest.raises(HTTPException):
        await call(rt, "google_finish", "myphone1", url=result)
    await call(rt, "google_finish", url=result)
    assert (await sync(rt))["google"] == "demo@example.org"
    with pytest.raises(HTTPException):
        await call(rt, "google_finish", url=result)
    await rt.close()


@pytest.mark.asyncio
async def test_browser_brief_requires_explicit_page_share_and_approval(tmp_path, monkeypatch):
    from pathlib import Path
    from server.thoth import inference

    async def fake(messages):
        assert "example page" in messages[1]["content"]
        yield "A concise summary."

    monkeypatch.setattr(inference, "stream", fake)
    rt = Runtime(1, tmp_path)
    key = "chrometest"
    await call(rt, "sync", key, kind="chrome", name="Browser")
    lesson = dict(name="Read later", blocks=[
        dict(template="browser.brief", params={"title": "../../Brief"}),
        dict(template="device.alerts", params={"alerts": "off"})])
    plan = await call(rt, "preview", key, **lesson)
    await call(rt, "save", key, **lesson, digest=plan["digest"])
    with pytest.raises(HTTPException):
        await call(rt, "run", key, name=lesson["name"])
    result = await call(rt, "run", key, name=lesson["name"],
                        page={"title":"Sample", "text":"example page"})
    task_id = result["task"]
    assert not list(tmp_path.rglob("*.md"))
    rt.tasks.control(task_id, "launch")
    await rt.tasks.workers[task_id]
    task = rt.tasks.task(task_id)
    assert task["status"] == "done"
    path = Path(task["steps"][2]["verified"])
    assert path.parent == tmp_path / "1" / "Research"
    assert "A concise summary" in path.read_text()
    assert rt.store.get("shared-page." + task_id) is None
    assert not rt.store.get("companions")[key]["alerts"]
    await rt.close()


@pytest.mark.asyncio
async def test_drive_worker_refresh_respects_newer_login(tmp_path, monkeypatch):
    from server.thoth import tasks, google
    import threading
    import asyncio

    rt = Runtime(1, tmp_path)
    monkeypatch.setattr(tasks, "TASKS_LOCAL", str(tmp_path))
    token = {"refresh_token": "original", "email": "me@example.org"}
    rt.store.put("google_token", token)
    client = google.httpx.Client
    monkeypatch.setattr(google.httpx, "Client", lambda **kwargs: client(trust_env=False, **kwargs))
    main_thread = threading.get_ident()
    loop = asyncio.get_running_loop()

    def worker(spec, host, drive):
        assert threading.get_ident() != main_thread
        drive.token["access_token"] = "fresh"
        if spec.get("replace"):
            loop.call_soon_threadsafe(rt.store.put, "google_token", {"refresh_token": "newer"})
        return {"status": "done"}

    monkeypatch.setattr(rt.tasks, "_docs_create", worker)
    for replace in [False, True]:
        rt.store.put("google_token", token)
        await rt.tasks._run({"id": "test"}, {"kind": "docs.create", "spec": {"replace": replace}})
        current = rt.store.get("google_token")
        assert current == ({"refresh_token": "newer"} if replace else dict(token, access_token="fresh"))
    await rt.close()
