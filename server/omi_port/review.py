"""D6 typed memory changes: the single-authority proposal/audit trail.

Every memory mutation the pipeline proposes lands twice: the mutation
itself in ``app_doc`` (the canonical store) and a typed change record —
``add``/``update``/``remove``/``no-op`` — with provenance and undo state.
``/v1/review/changes`` reads the trail; ``undo``/``redo`` move the target
doc between the payload and the captured ``previous`` value.

Change docs live in ``app_doc`` under kind ``review_change`` — same store,
no second authority.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from server.db import User

CHANGE_KIND = "review_change"
_OPS = {"add", "update", "remove", "no-op"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _doc_get(db: Session, user: User, kind: str, doc_id: str) -> Optional[Dict[str, Any]]:
    row = db.execute(text(
        "SELECT body FROM app_doc WHERE user_id = :u AND kind = :k AND doc_id = :d"),
        {"u": user.userId, "k": kind, "d": doc_id}).fetchone()
    if not row:
        return None
    try:
        return json.loads(row[0])
    except (TypeError, ValueError):
        return None


def _doc_put(db: Session, user: User, kind: str, doc: Dict[str, Any]) -> None:
    db.execute(text(
        "INSERT INTO app_doc (user_id, kind, doc_id, body, created_at) "
        "VALUES (:u, :k, :d, :b, CURRENT_TIMESTAMP) "
        "ON CONFLICT (user_id, kind, doc_id) DO UPDATE SET body = EXCLUDED.body"),
        {"u": user.userId, "k": kind, "d": str(doc["id"]), "b": json.dumps(doc)})


def _doc_del(db: Session, user: User, kind: str, doc_id: str) -> None:
    db.execute(text(
        "DELETE FROM app_doc WHERE user_id = :u AND kind = :k AND doc_id = :d"),
        {"u": user.userId, "k": kind, "d": doc_id})


def _commit(db: Session) -> None:
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise


def propose(db: Session, user: User, *, op: str, target_kind: str,
            doc_id: str, payload: Dict[str, Any],
            previous: Optional[Dict[str, Any]] = None,
            provenance: Optional[Dict[str, Any]] = None,
            applied: bool = True) -> Dict[str, Any]:
    """Record a typed change. ``applied=True`` marks the linked mutation
    already written by the caller (the change is the audit + undo handle)."""
    if op not in _OPS:
        raise ValueError(f"op must be one of {sorted(_OPS)}")
    change = {
        "id": uuid.uuid4().hex,
        "op": op,
        "target": target_kind,
        "doc_id": doc_id,
        "payload": payload,
        "previous": previous,
        "provenance": provenance or {},
        "state": "applied" if applied else "pending",
        "created_at": _now(),
        "updated_at": _now(),
    }
    _doc_put(db, user, CHANGE_KIND, change)
    _commit(db)
    return change


def list_changes(db: Session, user: User, limit: int = 50) -> List[Dict[str, Any]]:
    rows = db.execute(text(
        "SELECT body FROM app_doc WHERE user_id = :u AND kind = :k "
        "ORDER BY created_at DESC LIMIT :l"),
        {"u": user.userId, "k": CHANGE_KIND, "l": limit}).fetchall()
    out = []
    for (body,) in rows:
        try:
            out.append(json.loads(body))
        except (TypeError, ValueError):
            continue
    return out


def _apply_remove_or_restore(db: Session, user: User, change: Dict[str, Any],
                             *, undo: bool) -> None:
    """undo: revert the mutation; redo: replay it."""
    op, doc_id = change["op"], change["doc_id"]
    target = change["target"]
    if op == "add":
        if undo:
            _doc_del(db, user, target, doc_id)
        else:
            _doc_put(db, user, target, change["payload"])
    elif op == "remove":
        if undo and change.get("previous") is not None:
            _doc_put(db, user, target, change["previous"])
        else:
            _doc_del(db, user, target, doc_id)
    elif op == "update":
        if undo and change.get("previous") is not None:
            _doc_put(db, user, target, change["previous"])
        else:
            _doc_put(db, user, target, change["payload"])
    # no-op changes carry no mutation; state flips are audit-only.


def _transition(db: Session, user: User, change_id: str, *, undo: bool
                ) -> Optional[Dict[str, Any]]:
    change = _doc_get(db, user, CHANGE_KIND, change_id)
    if change is None:
        return None
    want_state = "undone" if undo else "applied"
    if change["state"] == want_state:
        return change
    # only applied → undone → applied transitions exist
    if undo and change["state"] != "applied":
        return change
    if not undo and change["state"] != "undone":
        return change
    _apply_remove_or_restore(db, user, change, undo=undo)
    change["state"] = want_state
    change["updated_at"] = _now()
    _doc_put(db, user, CHANGE_KIND, change)
    _commit(db)
    return change


def undo(db: Session, user: User, change_id: str) -> Optional[Dict[str, Any]]:
    return _transition(db, user, change_id, undo=True)


def redo(db: Session, user: User, change_id: str) -> Optional[Dict[str, Any]]:
    return _transition(db, user, change_id, undo=False)
