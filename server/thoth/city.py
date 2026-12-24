"""Living City governance: pending civilization proposals become owner approval tasks.

Routine administration runs inside the Bedrock pack without inference; Thoth only sees
strategic proposals. Polls the local city bridge (deploy/city/bridge/edge_bridge.py)."""
import asyncio
import json
import logging
import os
import urllib.request

log = logging.getLogger(__name__)
TEMPLATE = "city.policy"


def _url():
    return os.getenv("THOTH_CITY_URL", "").rstrip("/")


def request(path, data=None):
    token = os.getenv("THOTH_CITY_TOKEN", "")
    if not _url() or not token:
        raise RuntimeError("Living City bridge not configured")
    req = urllib.request.Request(_url() + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=8) as res:
        return json.load(res)


def decide(proposal_id, decision):
    return request("/decision", {"id": proposal_id, "decision": decision})


def report():
    return request("/report")


def enact(proposal_id, decision, wait=12, sleep=None):
    """Queue a decision and wait for the city's verdict (the bridge 202 only means queued)."""
    import time
    sleep = sleep or time.sleep
    decide(proposal_id, decision)
    for _ in range(wait):
        sleep(1)
        last = (report() or {}).get("lastDecision") or {}
        if last.get("id") == proposal_id and last.get("decision") == decision:
            return last
    return None


def sync(engine, data):
    """Open one approval task per new pending proposal; returns the ids created."""
    proposals = ((data or {}).get("report") or {}).get("proposals") or []
    known = {t["params"].get("proposal") for t in engine.list(200) if t["template"] == TEMPLATE}
    created = []
    for p in proposals:
        pid = str(p.get("id", ""))
        if p.get("status") != "pending" or not pid or pid in known:
            continue
        task = engine.create(TEMPLATE, {"proposal": pid, "title": str(p.get("title", pid))[:120],
                                        "cost": str(p.get("cost", "")), "details": str(p.get("details", ""))[:400]},
                             source="city")
        engine.notify(task["id"], "Living City proposal", task["title"], level="action")
        created.append(pid)
    return created


def current_activity(engine):
    """Title of the work Thoth is overseeing right now; None when idle."""
    for status in ("running", "waiting", "pending_approval"):
        for t in engine.list(50):
            if t.get("status") == status:
                return str(t.get("title") or (t.get("params") or {}).get("title") or "a task")
    return None


async def watch(engine, interval=60):
    if not _url():
        return
    last_label = None
    while True:
        try:
            await asyncio.to_thread(request, "/refresh", {})
            await asyncio.sleep(3)
            sync(engine, await asyncio.to_thread(report))
            # Keep the governor's in-world nameTag reflecting the live task.
            label = (await asyncio.to_thread(current_activity, engine)) or "At the council"
            if label != last_label:
                await asyncio.to_thread(request, "/task", {"text": label[:120]})
                if last_label is not None and label != "At the council":
                    await asyncio.to_thread(request, "/announce", {"text": "Now overseeing: " + label[:160]})
                last_label = label
        except Exception as exc:
            log.debug("city poll failed: %s", exc)
        await asyncio.sleep(interval)
