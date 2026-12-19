import asyncio
import hashlib
import time
import uuid
from fastapi import HTTPException
from .plugins import READ_ONLY, work


class Scheduler:
    def __init__(self, runtime):
        self.runtime = runtime
        self.jobs = set()
        self.slots = asyncio.Semaphore(2)

    def recover(self):
        # A crash may occur after a tool changes the world. Never replay it blindly.
        self.runtime.store.db.execute("UPDATE runs SET status='interrupted' WHERE status IN ('queued','running')")

    def enqueue(self, plugin, prompt, source, *, key=None, task=None, automatic=False):
        rt = self.runtime
        if automatic and (plugin not in READ_ONLY or plugin not in rt.store.persona().autonomy):
            return None
        if plugin not in READ_ONLY and (plugin != "coding" or automatic):
            raise HTTPException(422, "Unsupported worker")
        if not prompt.strip():
            raise HTTPException(422, "Empty task")
        if automatic:
            key = "auto:" + hashlib.sha256(f"{plugin}:{prompt}:{int(time.time()//3600)}".encode()).hexdigest()
        if key:
            old = rt.store.db.execute("SELECT * FROM runs WHERE dedupe=?", (key,)).fetchone()
            if old:
                if old["prompt"] != prompt or old["plugin"] != plugin:
                    raise HTTPException(409, "Run ID conflict")
                return {"task_id": old["id"], "state": old["status"]}
        if len(self.jobs) >= 24:
            raise HTTPException(429, "Task queue full")
        run_id = uuid.uuid4().hex
        prepared = None
        if plugin == "coding":
            from server.v1.local_tasks import LocalTaskRequest, prepare_task
            task = task or LocalTaskRequest(prompt=prompt)
            run_id, directory = prepare_task(task)
            prepared = directory, task
        rt.store.db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",
                            (run_id, source, plugin, prompt, "queued", "", time.time(), key))
        rt.events.emit("run.queued", run_id, source, plugin=plugin)
        job = asyncio.create_task(self._run(run_id, plugin, prompt, source, prepared, automatic))
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)
        return {"task_id": run_id, "state": "queued"}

    async def _run(self, key, plugin, prompt, source, prepared, automatic):
        rt = self.runtime

        def update(status, output=""):
            rt.store.db.execute("UPDATE runs SET status=?,output=? WHERE id=?", (status, output[:8000], key))
            rt.events.emit("run." + status, key, source, plugin=plugin)

        try:
            async with self.slots:
                persona = rt.store.persona()
                if automatic and (plugin not in persona.autonomy or not persona.memory_read):
                    update("cancelled")
                    return
                update("running")
                if prepared:
                    from server.v1.local_tasks import execute_task
                    result = await asyncio.to_thread(execute_task, key, *prepared, rt.owner)
                    output = result["content"]
                else:
                    items = rt.store.evidence(0, time.time()) if persona.memory_read else []
                    output = await asyncio.to_thread(work, plugin, prompt, items, persona.interests)
                update("done", output)
                if rt.store.persona().memory_write:
                    rt.store.observe("run:" + key, source, "worker", output)
                if not automatic:
                    rt.trigger("worker")
        except asyncio.CancelledError:
            update("interrupted")
            raise
        except Exception as exc:
            update("failed", type(exc).__name__)
