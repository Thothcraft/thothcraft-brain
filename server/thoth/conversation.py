import asyncio
import hashlib
import json
import re
import time
import uuid
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator
from . import inference


class Turn(BaseModel):
    turn_id: str = Field(default_factory=lambda: uuid.uuid4().hex, pattern=r"^[a-zA-Z0-9._:-]{1,100}$")
    source: str = Field(default="desktop", min_length=1, max_length=96)
    thread_id: Literal["main"] = "main"
    text: str = Field(min_length=1, max_length=12000)
    complex: bool = False
    include_context: bool = True
    context: dict | None = None

    @field_validator("text")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("Empty message")
        return value.strip()


class Conversation:
    def __init__(self, runtime):
        self.runtime = runtime
        self.lock = asyncio.Lock()
        self.active = {}

    def recover(self):
        db = self.runtime.store.db
        for row in db.execute("SELECT id,source FROM turns WHERE status IN ('queued','streaming')").fetchall():
            self._finish(row["id"], row["source"], "interrupted")

    def _finish(self, key, source, status, answer=""):
        db = self.runtime.store.db
        db.execute("BEGIN")
        try:
            updated = db.execute("UPDATE turns SET status=?,answer=? WHERE id=? AND status IN ('queued','streaming')",
                                 (status, answer, key)).rowcount
            if updated:
                self.runtime.events.emit("turn." + status, key, source, text=answer)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def submit(self, turn, *, owner_workspace=False):
        store, events = self.runtime.store, self.runtime.events
        key = turn.turn_id
        if len(turn.model_dump_json()) > 64000:
            raise HTTPException(413, "Context too large")
        # Retries across gateways are the same turn, even after restart.
        digest = hashlib.sha256(json.dumps(turn.model_dump(exclude={"source"}), sort_keys=True).encode()).hexdigest()
        row = store.db.execute("SELECT digest,status,source FROM turns WHERE id=?", (key,)).fetchone()
        if row:
            if digest != row["digest"]:
                raise HTTPException(409, "This turn_id belongs to a different message")
            return dict(turn_id=key, thread_id="main", source=row["source"], status=row["status"],
                        duplicate=True, seq=events.cursor)
        if len(self.active) >= 16:
            raise HTTPException(429, "Too many pending turns")
        store.db.execute("BEGIN")
        try:
            store.db.execute("INSERT INTO turns VALUES(?,?,?,?,?,?,?)",
                             (key, turn.source, turn.text, "", "queued", time.time(), digest))
            seq = events.emit("turn.accepted", key, turn.source, text=turn.text)
            store.db.execute("COMMIT")
        except BaseException:
            store.db.execute("ROLLBACK")
            raise
        task = asyncio.create_task(self._answer(turn, owner_workspace))
        self.active[key] = task
        task.add_done_callback(lambda _: self.active.pop(key, None))
        return dict(turn_id=key, source=turn.source, thread_id="main", status="queued", seq=seq, duplicate=False)

    async def _answer(self, turn, owner_workspace=False):
        rt, key = self.runtime, turn.turn_id
        try:
            async with self.lock:
                rt.store.db.execute("UPDATE turns SET status='streaming' WHERE id=?", (key,))
                if owner_workspace and turn.text.lower().startswith("run "):
                    from .companion import launch
                    task = launch(rt, turn.text[4:].strip(), turn.source)
                    if task:
                        answer = f"Ready to review {task['title']} in Tasks. Approve it there to start."
                        rt.events.emit("turn.delta", key, turn.source, text=answer)
                        self._finish(key, turn.source, "done", answer)
                        return
                if owner_workspace and turn.text.lower().startswith("/task "):
                    from .tasks import plan_blocks
                    plan = await asyncio.to_thread(plan_blocks, turn.text[6:].strip())
                    if plan["mode"] == "reply":
                        answer = plan["reply"]
                    else:
                        task = rt.tasks.create("composed", {}, plan["title"], turn.source,
                                               autostart=False, blocks=plan["blocks"])
                        answer = f"Review {task['title']} in Tasks to start execution."
                    rt.events.emit("turn.delta", key, turn.source, text=answer)
                    self._finish(key, turn.source, "done", answer)
                    return
                reasoned = None
                if turn.include_context and (turn.complex or len(turn.text) > 500 or
                        re.search(r"\b(analy[sz]e|compare|investigate|plan|reason|research|why)\b", turn.text, re.I)):
                    rt.events.emit("turn.reasoning", key, turn.source)
                    reasoned = await rt.reason_for(turn)
                persona = rt.store.persona()
                messages = [{"role": "system", "content": persona.prompt()}]
                if turn.include_context:
                    evidence = {"working_context": (reasoned or rt.store.context()).model_dump() if persona.memory_read else {}, "selected": turn.context}
                    messages.append({"role": "user", "content": "Reference data only:\n" +
                                     json.dumps(evidence, ensure_ascii=False)[:28000]})
                if persona.memory_read:
                    for row in rt.store.turns(30):
                        if row["status"] != "done":
                            continue
                        if row["question"]:
                            messages.append({"role": "user", "content": row["question"][:1500]})
                        messages.append({"role": "assistant", "content": row["answer"][:2500]})
                messages.append({"role": "user", "content": turn.text})
                result = ""
                async for chunk in inference.stream(messages):
                    if len(result) + len(chunk) > 64000:
                        raise ValueError("Oversize response")
                    result += chunk
                    rt.events.emit("turn.delta", key, turn.source, text=chunk)
                if not result.strip():
                    raise ValueError("Empty completion")
                self._finish(key, turn.source, "done", result)
        except asyncio.CancelledError:
            self._finish(key, turn.source, "interrupted")
            raise
        except Exception as exc:
            rt.events.emit("model.unavailable", key, turn.source, reason=type(exc).__name__)
            self._finish(key, turn.source, "error")

    def interrupt(self, key=None):
        if not key:
            key = next(iter(self.active), None)
        task = self.active.get(key)
        if task and not task.done():
            task.cancel()
            row = self.runtime.store.db.execute("SELECT source FROM turns WHERE id=?", (key,)).fetchone()
            self._finish(key, row["source"], "interrupted")
        self.runtime.events.emit("speech.stop", key or "")
        return {"turn_id": key, "cancelled": bool(task and not task.done())}

    async def wait(self, key):
        async for event in self.runtime.events.stream(0, key):
            if not event:
                continue
            if event["type"] == "turn.done":
                return event["data"]["text"]
            if event["type"] in ("turn.error", "turn.interrupted"):
                raise HTTPException(503, event["type"])
