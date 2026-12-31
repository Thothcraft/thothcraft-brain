import asyncio
import os
import time
from . import cognition
from .conversation import Conversation
from .events import Events
from .scheduler import Scheduler
from .tasks import Engine
from .working_context import Store


class Runtime:
    def __init__(self, owner, directory=None):
        self.owner = int(owner)
        self.store = Store(owner, directory)
        self.events = Events(self.store)
        self.conversation = Conversation(self)
        self.scheduler = Scheduler(self)
        self.tasks = Engine(self)
        self.pending = asyncio.Event()
        self.reasons = set()
        self.reason_lock = asyncio.Lock()
        self.last_source = "desktop"
        self.tickets = {}
        self.sessions = {}
        self.worker = None
        self.state = "starting"
        self.generation = 0
        self.question_jobs = set()

    def start(self):
        self.conversation.recover()
        self.scheduler.recover()
        self.tasks.recover()
        self.worker = asyncio.create_task(self.loop())
        from . import city, companion
        self.reminders = asyncio.create_task(companion.reminders(self))
        self.city_watch = asyncio.create_task(city.watch(self.tasks))
        self.trigger("startup")

    def trigger(self, reason):
        self.reasons.add(reason)
        self.pending.set()

    async def _cycle(self, reasons, question=""):
        async with self.reason_lock:
            self.state = "reasoning"
            self.events.emit("presence", value=self.state)
            try:
                result = await cognition.cycle(self, reasons, question)
                self.state = "available"
                return result
            except Exception as exc:
                self.state = "degraded"
                self.events.emit("context.error", reason=type(exc).__name__)
            finally:
                self.events.emit("presence", value=self.state)

    async def reason_for(self, turn):
        # A slow sensor pass must not freeze the conversation. Keep the last good revision.
        if self.reason_lock.locked() or self.question_jobs:
            return None
        job = asyncio.create_task(self._cycle({"question"}, turn.text))
        self.question_jobs.add(job)
        job.add_done_callback(self.question_jobs.discard)
        try:
            return await asyncio.wait_for(asyncio.shield(job), timeout=45)
        except asyncio.TimeoutError:
            self.events.emit("reasoning.timeout", turn.turn_id, turn.source)

    async def loop(self):
        interval = max(60, int(os.getenv("THOTH_INTERVAL_SECONDS", "600")))
        deadline = time.monotonic() + interval
        while True:
            try:
                await asyncio.wait_for(self.pending.wait(), max(0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                self.reasons.add("periodic")
                deadline = time.monotonic() + interval
            if self.reasons <= {"periodic", "worker"} and self.tasks.agent_lock.locked():
                # One local GPU: an owner task's agent step outranks background cognition.
                deadline = time.monotonic() + 120
                self.pending.clear()
                continue
            self.pending.clear()
            reasons, self.reasons = self.reasons, set()
            await self._cycle(reasons)
            await asyncio.sleep(1)

    async def close(self):
        tasks = [*self.conversation.active.values(), *self.scheduler.jobs, *self.question_jobs]
        if getattr(self, "reminders", None):
            tasks.append(self.reminders)
        if self.worker:
            tasks.append(self.worker)
        if getattr(self, "city_watch", None):
            tasks.append(self.city_watch)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.tasks.close()
        self.store.db.close()


_current = None


def current(user=None):
    from fastapi import HTTPException
    if _current is None or (user is not None and int(user.userId) != _current.owner):
        raise HTTPException(503, "Owner runtime unavailable")
    return _current


async def serve(app, resolve_owner):
    """One process holds the owner ledger. Enrollment can complete after boot."""
    import fcntl
    from pathlib import Path
    from fastapi import HTTPException
    from server.db import SessionLocal
    global _current
    while True:
        try:
            with SessionLocal() as db:
                owner_id = resolve_owner(db).userId
            break
        except HTTPException as exc:
            if exc.status_code != 503:
                raise
            await asyncio.sleep(3)
    path = Path(os.getenv("THOTH_STATE_DIR", "/data/thoth"))
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (path / f"{owner_id}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rt = Runtime(owner_id)
        try:
            from .compat import migrate
            migrate(rt)
            _current = app.state.thoth = rt
            rt.start()
            await rt.worker
        finally:
            _current = app.state.thoth = None
            await rt.close()
