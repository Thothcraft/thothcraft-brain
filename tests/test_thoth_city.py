"""Living City proposals become approval tasks; owner rejection is relayed once."""
import pytest

from server.thoth import city
from server.thoth.runtime import Runtime

REPORT = {"report": {"status": "ready", "proposals": [
    {"id": "P3", "title": "Expand the school", "cost": 120, "details": "Adds 12 seats.", "status": "pending"},
    {"id": "P4", "title": "Old", "status": "resolved"}]}}


@pytest.fixture
def engine(tmp_path, monkeypatch):
    rt = Runtime(7, tmp_path)
    monkeypatch.setattr(rt.tasks, "start", lambda _: None)
    yield rt.tasks
    rt.store.db.close()


def test_pending_proposal_opens_one_approval_task(engine):
    assert city.sync(engine, REPORT) == ["P3"]
    assert city.sync(engine, REPORT) == []
    task = next(t for t in engine.list() if t["template"] == city.TEMPLATE)
    assert task["title"] == "City proposal: Expand the school"
    assert [s["kind"] for s in task["steps"]] == ["approve", "city.decision"]
    assert task["steps"][1]["spec"]["proposal"] == "P3"


def test_rejection_is_sent_to_city(engine, monkeypatch):
    sent = []
    monkeypatch.setattr(city, "decide", lambda pid, d: sent.append((pid, d)) or {"queued": True})
    city.sync(engine, REPORT)
    task = next(t for t in engine.list() if t["template"] == city.TEMPLATE)
    engine._set_task(task["id"], status="waiting")
    engine._set_step(task["id"], "review", status="waiting", ask="Approve?")
    engine.control(task["id"], "approve", step="review", approve=False)
    assert sent == [("P3", "reject")]
    assert engine.task(task["id"])["status"] == "cancelled"


@pytest.mark.parametrize("verdict,status", [
    ({"id": "P3", "decision": "approve", "ok": True}, "done"),
    ({"id": "P3", "decision": "approve", "ok": False, "reason": "insufficient treasury"}, "failed"),
    (None, "failed")])
def test_step_reports_the_city_verdict(engine, monkeypatch, verdict, status):
    monkeypatch.setattr(city, "decide", lambda pid, d: {"queued": True})
    monkeypatch.setattr(city, "report", lambda: {"lastDecision": verdict})
    monkeypatch.setattr(city.time if hasattr(city, "time") else __import__("time"), "sleep", lambda _: None)
    out = engine._city_decision({"proposal": "P3", "decision": "approve"}, None)
    assert out["status"] == status
    if verdict and not verdict["ok"]:
        assert "insufficient treasury" in out["output"]
