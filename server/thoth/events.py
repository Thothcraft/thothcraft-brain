import asyncio
import json
import time


class Events:
    def __init__(self, store):
        self.store = store
        self.changed = asyncio.Event()

    @property
    def cursor(self):
        return self.store.db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]

    def emit(self, kind, turn_id="", source="brain", **data):
        cursor = self.store.db.execute("INSERT INTO events(stamp,kind,turn_id,source,data) VALUES (?,?,?,?,?)",
                                       (time.time(), kind, turn_id, source, json.dumps(data)))
        self.changed.set()
        self.changed = asyncio.Event()
        return cursor.lastrowid

    def read(self, after=0, turn_id=None):
        sql = "SELECT * FROM events WHERE seq>?"
        args = [after]
        if turn_id:
            sql += " AND turn_id=?"
            args.append(turn_id)
        rows = self.store.db.execute(sql + " ORDER BY seq LIMIT 256", args)
        return [dict(seq=r["seq"], type=r["kind"], turn_id=r["turn_id"],
                     source=r["source"], thread_id="main", at=r["stamp"],
                     data=json.loads(r["data"])) for r in rows]

    async def stream(self, after, turn_id=None):
        while True:
            changed = self.changed
            batch = self.read(after, turn_id)
            if not batch:
                try:
                    await asyncio.wait_for(changed.wait(), 12)
                except asyncio.TimeoutError:
                    yield None
                continue
            for event in batch:
                after = event["seq"]
                yield event
                if turn_id and event["type"] in ("turn.done", "turn.error", "turn.interrupted"):
                    return
