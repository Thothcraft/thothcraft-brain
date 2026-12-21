"""Owner controls are state transitions, not ways around task gates."""
import asyncio

import pytest
from fastapi import HTTPException

from server.thoth import google
from server.thoth.gateway import TaskControl
from server.thoth.runtime import Runtime
from server.thoth.tasks import expand


@pytest.fixture
def engine(tmp_path, monkeypatch):
    rt = Runtime(7, tmp_path)
    monkeypatch.setattr(rt.tasks, "start", lambda _: None)
    yield rt.tasks
    rt.store.db.close()


def waiting(engine, template, step):
    task = engine.create(template, {})
    engine._set_task(task["id"], status="waiting")
    engine._set_step(task["id"], step, status="waiting", ask="Owner input")
    return task["id"]


def step(engine, task_id, step_id):
    return next(s for s in engine.task(task_id)["steps"] if s["id"] == step_id)


@pytest.mark.parametrize("template,step_id,action,kwargs", [
    ("drive.upload", "google", "approve", {"approve": True}),
    ("drive.upload", "google", "answer", {"text": "connected"}),
    ("code.change", "review", "answer", {"text": "yes"}),
    ("agent.task", "work", "approve", {"approve": True}),
    ("agent.task", "work", "answer", {"text": "  "}),
    ("code.change", "review", "approve", {}),
])
def test_wrong_control_leaves_gate_unchanged(engine, template, step_id, action, kwargs):
    task_id = waiting(engine, template, step_id)
    before = engine.task(task_id)
    with pytest.raises(HTTPException) as err:
        engine.control(task_id, action, step=step_id, **kwargs)
    assert err.value.status_code in (409, 422)
    assert engine.task(task_id) == before


def test_approval_must_be_explicit_and_declined_task_is_terminal(engine):
    assert TaskControl(action="approve").approve is None
    task_id = waiting(engine, "code.change", "review")
    declined = engine.control(task_id, "approve", step="review", approve=False)
    assert declined["status"] == "cancelled"
    assert step(engine, task_id, "review")["status"] == "failed"
    with pytest.raises(HTTPException):
        engine.control(task_id, "retry")
    assert engine.task(task_id) == declined


def test_approve_and_answer_each_satisfy_only_their_own_gate(engine):
    task_id = waiting(engine, "code.change", "review")
    engine.control(task_id, "approve", approve=True)
    assert step(engine, task_id, "review")["verified"] == "approved by owner"
    task_id = waiting(engine, "agent.task", "work")
    engine.control(task_id, "answer", step="work", text="  details  ")
    assert step(engine, task_id, "work")["status"] == "pending"
    assert engine.task(task_id)["notes"][-1]["text"] == "Q: Owner input\nA: details"


@pytest.mark.parametrize("status", ["queued", "running", "waiting", "paused", "done", "cancelled"])
def test_retry_rejects_nonfailed_tasks(engine, status):
    task_id = engine.create("agent.task", {})["id"]
    engine._set_task(task_id, status=status)
    before = engine.task(task_id)
    with pytest.raises(HTTPException):
        engine.control(task_id, "retry")
    assert engine.task(task_id) == before


def test_retry_keeps_completed_work_and_clears_failed_step_errors(engine):
    task_id = engine.create("code.change", {})["id"]
    engine._set_step(task_id, "edit", status="done", verified="saved")
    engine._set_step(task_id, "test", status="failed", output="failed", verified="old")
    engine._set_task(task_id, status="failed", error="test failure")
    engine.control(task_id, "retry")
    assert step(engine, task_id, "edit")["verified"] == "saved"
    failed = step(engine, task_id, "test")
    assert (failed["status"], failed["output"], failed["verified"]) == ("pending", "", "")


def test_paused_gate_cannot_be_implicitly_resumed(engine):
    task_id = waiting(engine, "code.change", "review")
    engine.control(task_id, "pause")
    with pytest.raises(HTTPException):
        engine.control(task_id, "approve", approve=True)
    assert engine.task(task_id)["status"] == "paused"
    assert step(engine, task_id, "review")["status"] == "waiting"
    engine.control(task_id, "resume")
    assert engine.control(task_id, "approve", approve=True)["status"] == "running"


def test_ambiguous_waiting_step_rejected(engine):
    task_id = waiting(engine, "code.change", "review")
    engine._set_step(task_id, "edit", status="waiting", ask="another question")
    with pytest.raises(HTTPException):
        engine.control(task_id, "approve", approve=True)


def test_nested_mark_upload_preserves_approval_and_integration_dependencies():
    steps = {s["id"]: s for s in expand("mark.upload", {"folder": "/tmp/sub", "drive_folder": "Feedback"})}
    assert steps["review"]["needs"] == ["mark/mark"]
    assert steps["upload/google"]["needs"] == ["review"]
    assert steps["upload/upload"]["needs"] == ["upload/google"]
    assert steps["upload/upload"]["path"] == "/tmp/sub/feedback.md"


@pytest.mark.asyncio
async def test_integration_gate_requires_account_and_stop_cannot_reopen_it(tmp_path, monkeypatch):
    from server.thoth import tasks
    monkeypatch.setattr(tasks, "Host", lambda _: object())
    email = None
    monkeypatch.setattr(google, "account", lambda _: email)
    rt = Runtime(7, tmp_path)
    try:
        task_id = rt.tasks.create("drive.upload", {})["id"]
        for _ in range(100):
            if rt.tasks.task(task_id)["status"] == "waiting":
                break
            await asyncio.sleep(.001)
        assert step(rt.tasks, task_id, "google")["status"] == "waiting"
        # Stop and then wake with valid credentials: a stale worker must not
        # resurrect the cancelled integration step.
        rt.tasks.control(task_id, "stop")
        email = "owner@example.test"
        rt.tasks.integration_ready("google")
        await asyncio.wait_for(rt.tasks.workers[task_id], 1)
        assert rt.tasks.task(task_id)["status"] == "cancelled"
        assert step(rt.tasks, task_id, "google")["status"] == "cancelled"
    finally:
        await rt.close()
