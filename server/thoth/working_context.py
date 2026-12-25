import json
import os
import sqlite3
import time
from pathlib import Path
from pydantic import BaseModel, Field
from .persona import Persona


class Action(BaseModel):
    plugin: str = Field(max_length=40)
    prompt: str = Field(min_length=1, max_length=2000)


class WorkingContext(BaseModel):
    revision: int = 0
    updated_at: str = ""
    current_situation: dict = Field(default_factory=dict)
    relevant_memories: list[str] = Field(default_factory=list, max_length=40)
    active_goals: list[str] = Field(default_factory=list, max_length=30)
    open_tasks: list[str] = Field(default_factory=list, max_length=40)
    recent_findings: list[str] = Field(default_factory=list, max_length=40)
    pending_decisions: list[str] = Field(default_factory=list, max_length=30)
    persistent_interests: list[str] = Field(default_factory=list)
    proposed_actions: list[Action] = Field(default_factory=list, max_length=8)
    proactive_messages: list[str] = Field(default_factory=list, max_length=3)
    evidence_references: list[str] = Field(default_factory=list, max_length=100)


class Store:
    """One event-loop writer per owner. Keep synchronous transactions short, never across await."""
    def __init__(self, owner, directory=None):
        folder = Path(directory or os.getenv("THOTH_STATE_DIR", "/data/thoth")) / str(int(owner))
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(folder / "gateway.sqlite3", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS docs (name TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS revisions (revision INTEGER PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS turns (id TEXT PRIMARY KEY, source TEXT, question TEXT,
            answer TEXT, status TEXT, created REAL, digest TEXT);
        CREATE TABLE IF NOT EXISTS turn_tasks (turn_id TEXT PRIMARY KEY, task_id TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, stamp REAL,
            kind TEXT, turn_id TEXT, source TEXT, data TEXT);
        CREATE INDEX IF NOT EXISTS event_turn ON events(turn_id,seq);
        CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, source TEXT, plugin TEXT,
            prompt TEXT, status TEXT, output TEXT, created REAL, dedupe TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS evidence (id TEXT PRIMARY KEY, source TEXT, kind TEXT,
            content TEXT, stamp REAL);
        """)

    def put(self, name, data):
        self.db.execute("INSERT OR REPLACE INTO docs VALUES (?,?)", (name, json.dumps(data)))

    def get(self, name, default=None):
        row = self.db.execute("SELECT data FROM docs WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def persona(self):
        return Persona.model_validate(self.get("persona", {}))

    def context(self):
        row = self.db.execute("SELECT data FROM revisions ORDER BY revision DESC LIMIT 1").fetchone()
        ctx = WorkingContext.model_validate_json(row[0]) if row else WorkingContext()
        policy = self.persona()
        if not policy.memory_read:
            ctx = WorkingContext(revision=ctx.revision, updated_at=ctx.updated_at)
        ctx.persistent_interests = policy.interests
        return ctx

    def save(self, context, watermark, evidence_watermark=None):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("INSERT INTO revisions VALUES (?,?)",
                            (context.revision, context.model_dump_json()))
            self.put("watermark", watermark)
            if evidence_watermark is not None:
                self.put("evidence_watermark", evidence_watermark)
            self.db.execute("DELETE FROM revisions WHERE revision<=?", (context.revision - 144,))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def turns(self, limit=100, offset=0):
        rows = self.db.execute("SELECT id AS turn_id,source,question,answer,status,created, (SELECT task_id FROM turn_tasks WHERE turn_id=turns.id) AS task_id FROM turns "
                               "ORDER BY rowid DESC LIMIT ? OFFSET ?", (limit, offset))
        return [dict(row, thread_id="main") for row in rows][::-1]

    def runs(self):
        return [dict(row) for row in self.db.execute(
            "SELECT id,source,plugin,prompt,status,output,created FROM runs ORDER BY rowid DESC LIMIT 100")]

    def evidence(self, since, until):
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM evidence WHERE stamp>? AND stamp<=? ORDER BY stamp DESC LIMIT 100",
            (since, until))]

    def observe(self, key, source, kind, content):
        return self.db.execute("INSERT OR IGNORE INTO evidence VALUES (?,?,?,?,?)",
                               (key, source, kind, content[:4000], time.time())).rowcount
