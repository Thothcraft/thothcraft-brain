"""Brain v1 context API — entities, relationships, evidence, state, events.

The context model (Architecture §30–§35): entities are canonical objects,
relationships are subject–predicate–object edges with validity windows,
evidence wraps observations/predictions with provenance (predictions are
evidence, never truth), states are derived statements with evidence links,
and events are the discrete transitions emitted when a state changes.

All rows are user-scoped — tenant isolation everywhere.
"""

from __future__ import annotations

import json
import logging
import math
from collections import OrderedDict
from threading import Lock
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from server.auth import get_current_user, get_scoped_principal
from server.db import (
    ContextEntity, ContextEvent, ContextEvidence, ContextRelationship,
    ContextState, User, get_db,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/context", tags=["v1", "context"])


# ---------------------------------------------------------------------------
# Confirmed-fact precedence (FR-SPA-07): user-confirmed facts survive later
# inference. A fact is "confirmed" when its provenance marks it:
#   * entity        — attributes["_confirmed"] is true
#   * relationship  — source or provenance["confirmed"] flags it
#   * state         — estimator is a reserved confirmed source
# A non-confirmed write can never overwrite, contradict or resurrect a live
# confirmed fact; it gets 409 confirmed_fact (or a dedupe no-op). A confirmed
# write may supersede — that is how the user corrects a confirmed fact.
# ---------------------------------------------------------------------------

_CONFIRMED_SOURCES = ("user", "confirmed", "manual")


def is_confirmed_source(source: Optional[str]) -> bool:
    """True when ``source``/``estimator`` is a reserved confirmed marker
    (``user``, ``confirmed``, ``manual`` — bare or ``<prefix>/…``/``:…``)."""
    s = (source or "").strip().lower()
    return any(s == p or s.startswith(p + "/") or s.startswith(p + ":")
               for p in _CONFIRMED_SOURCES)


def entity_is_confirmed(entity: Optional[ContextEntity]) -> bool:
    if entity is None:
        return False
    try:
        attrs = json.loads(entity.attributes) if entity.attributes else {}
    except (TypeError, ValueError):
        return False
    return isinstance(attrs, dict) and bool(attrs.get("_confirmed"))


def rel_is_confirmed(rel: ContextRelationship) -> bool:
    if is_confirmed_source(getattr(rel, "source", "") or ""):
        return True
    try:
        prov = json.loads(rel.provenance) if rel.provenance else {}
    except (TypeError, ValueError):
        return False
    return isinstance(prov, dict) and bool(prov.get("confirmed"))


def _confirmed_conflict(detail: str, **extra: Any) -> HTTPException:
    return HTTPException(status_code=409,
                         detail={"error": "confirmed_fact",
                                 "detail": detail, **extra})


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class EntityIn(BaseModel):
    id: str = Field(min_length=1, max_length=255)          # e.g. "person:gad"
    kind: str = Field(min_length=1, max_length=80)
    name: Optional[str] = None
    attributes: Dict[str, Any] = Field(default_factory=dict)


class RelationshipIn(BaseModel):
    subject: str
    predicate: str
    object: str
    valid_from: Optional[float] = None
    valid_until: Optional[float] = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source: str = ""
    provenance: Dict[str, Any] = Field(default_factory=dict)
    # Endpoints must exist as entities unless explicitly marked unresolved
    # (external/not-yet-known graph objects).
    allow_unresolved: bool = False


class EvidenceIn(BaseModel):
    key: str                                               # versioned key
    value: Any = None
    timestamp: Optional[float] = None
    external_id: Optional[str] = None                      # producer idempotency key
    source_id: str = ""
    device_id: str = ""
    prediction_id: str = ""
    observation_id: str = ""
    model_id: str = ""
    model_version: str = ""
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    execution_class: str = ""
    provenance: Dict[str, Any] = Field(default_factory=dict)


_TRANSITION_TYPES = {"entered", "exited", "changed"}


class StateIn(BaseModel):
    """Estimator output. The generic store knows value changed/unchanged;
    semantic transition type (entered/exited) is supplied by the estimator
    or a registered context schema — never guessed from value strings."""
    key: str
    value: Any = None
    entity_id: str = ""
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    since: Optional[float] = None
    valid_until: Optional[float] = None
    evidence_ids: List[str] = Field(default_factory=list)
    estimator: str = Field(min_length=1)                   # required attribution
    transition: Optional[str] = None                       # entered|exited|changed


# ---------------------------------------------------------------------------
# Entities
# ---------------------------------------------------------------------------

@router.get("/entities")
async def list_entities(
    kind: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    q = db.query(ContextEntity).filter(
        ContextEntity.user_id == current_user.userId,
        ContextEntity.retired_at.is_(None))
    if kind:
        q = q.filter(ContextEntity.kind == kind)
    return {"entities": [e.to_dict() for e in
                         q.order_by(ContextEntity.entity_key).all()]}


def apply_entity(db: Session, user_id: int,
                 body: EntityIn) -> ContextEntity:
    """Upsert one entity row — shared by the REST endpoint and the
    context-form (LLM) submission path so both enforce identical
    semantics."""
    entity = db.query(ContextEntity).filter(
        ContextEntity.user_id == user_id,
        ContextEntity.entity_key == body.id).first()
    if entity is None:
        entity = ContextEntity(user_id=user_id,
                               entity_key=body.id, kind=body.kind)
        db.add(entity)
    elif (entity_is_confirmed(entity)
          and not (isinstance(body.attributes, dict)
                   and body.attributes.get("_confirmed") is True)):
        # Confirmed entity — only a write that carries the marker back
        # may mutate it; inference cannot rewrite confirmed attributes.
        raise _confirmed_conflict(
            "entity attributes are user-confirmed", entity=body.id)
    entity.retired_at = None  # resurrect if previously retired
    entity.name = body.name or entity.name
    entity.attributes = json.dumps(body.attributes or {})
    db.commit()
    db.refresh(entity)
    return entity


@router.post("/entities", status_code=201)
async def upsert_entity(
    body: EntityIn,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return apply_entity(db, current_user.userId, body).to_dict()


@router.delete("/entities/{entity_key}")
async def delete_entity(
    entity_key: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    entity = db.query(ContextEntity).filter(
        ContextEntity.user_id == current_user.userId,
        ContextEntity.entity_key == entity_key,
        ContextEntity.retired_at.is_(None)).first()
    if not entity:
        raise HTTPException(status_code=404, detail="Entity not found")
    # Soft delete: relationships/evidence reference entity keys as strings,
    # so physical deletion would leave dangling graph references.
    entity.retired_at = time.time()
    db.commit()
    return {"ok": True, "id": entity_key, "retired_at": entity.retired_at}


# ---------------------------------------------------------------------------
# Relationships
# ---------------------------------------------------------------------------

@router.get("/relationships")
async def list_relationships(
    subject: Optional[str] = None,
    predicate: Optional[str] = None,
    active_only: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    q = db.query(ContextRelationship).filter(
        ContextRelationship.user_id == current_user.userId)
    if subject:
        q = q.filter(ContextRelationship.subject == subject)
    if predicate:
        q = q.filter(ContextRelationship.predicate == predicate)
    if active_only:
        now = time.time()
        q = q.filter(
            ContextRelationship.valid_from <= now,
            (ContextRelationship.valid_until.is_(None)) |
            (ContextRelationship.valid_until > now))
    rows = q.order_by(ContextRelationship.id).all()
    if active_only:
        rows = [r for r in rows if not (
            (r.predicate == "located_in" and r.subject == r.object) or
            (r.predicate == "located_in" and r.subject.startswith("device:")
             and r.source == "assumption"))]
    return {"relationships": [r.to_dict() for r in rows]}


def apply_relationship(db: Session, user_id: int,
                       body: RelationshipIn) -> ContextRelationship:
    """Create one relationship row — shared validation for REST and
    context-form submissions."""
    if body.predicate == "located_in" and body.subject == body.object:
        raise HTTPException(
            status_code=422,
            detail={"error": "a node cannot be located in itself",
                    "hint": "located_in must point to a distinct place entity"})
    if not body.allow_unresolved:
        missing = [
            key for key in (body.subject, body.object)
            if db.query(ContextEntity).filter(
                ContextEntity.user_id == user_id,
                ContextEntity.entity_key == key,
                ContextEntity.retired_at.is_(None)).first() is None
        ]
        if missing:
            raise HTTPException(
                status_code=422,
                detail={"error": "unresolved relationship endpoints",
                        "missing": missing,
                        "hint": "create the entities first or set "
                                "allow_unresolved=true"})
    now = time.time()
    incoming_confirmed = (is_confirmed_source(body.source)
                          or bool((body.provenance or {}).get("confirmed")))
    live = db.query(ContextRelationship).filter(
        ContextRelationship.user_id == user_id,
        ContextRelationship.subject == body.subject,
        ContextRelationship.predicate == body.predicate,
        ContextRelationship.valid_from <= now,
        (ContextRelationship.valid_until.is_(None)) |
        (ContextRelationship.valid_until > now)).all()
    confirmed = [r for r in live if rel_is_confirmed(r)]
    if confirmed and not incoming_confirmed:
        same = next((r for r in confirmed if r.object == body.object), None)
        if same is not None:
            return same          # re-assertion of a confirmed edge — dedupe
        raise _confirmed_conflict(
            "a confirmed relationship already holds for this "
            "subject/predicate",
            subject=body.subject, predicate=body.predicate)
    if incoming_confirmed:
        # A confirmed correction supersedes live confirmed edges on the
        # same subject+predicate pointing at a different object.
        for r in confirmed:
            if r.object != body.object:
                r.valid_until = now
    rel = ContextRelationship(
        user_id=user_id,
        subject=body.subject, predicate=body.predicate, object=body.object,
        valid_from=body.valid_from or now,
        valid_until=body.valid_until,
        confidence=body.confidence, source=body.source,
        provenance=json.dumps(body.provenance or {}))
    db.add(rel)
    db.commit()
    db.refresh(rel)
    return rel


@router.post("/relationships", status_code=201)
async def create_relationship(
    body: RelationshipIn,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return apply_relationship(db, current_user.userId, body).to_dict()


@router.delete("/relationships/{rel_id}")
async def end_relationship(
    rel_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """End a relationship (sets valid_until) — history is preserved."""
    rel = db.query(ContextRelationship).filter(
        ContextRelationship.id == rel_id,
        ContextRelationship.user_id == current_user.userId).first()
    if not rel:
        raise HTTPException(status_code=404, detail="Relationship not found")
    rel.valid_until = time.time()
    db.commit()
    return {"ok": True, "id": str(rel_id), "valid_until": rel.valid_until}


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------

@router.post("/evidence", status_code=201)
async def ingest_evidence(
    body: Any = Body(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Ingest one evidence item or a batch (``{"items": [...]}``)."""
    items = body.get("items") if isinstance(body, dict) else None
    if items is None:
        items = [body]
    rows = apply_evidence_items(db, current_user.userId, items)
    return {"evidence": [r.to_dict() for r in rows]}


# High-frequency evidence schemas are sampled to at most one row per
# (user, key, device) per interval. Raw per-observation pings (BLE RSSI,
# radio sightings, motion ticks) flooded context_evidence past 500MB in
# ~2 days; consumers only ever need the recent shape of this signal.
EVIDENCE_SAMPLE_INTERVAL_S = {
    "ble.rssi.v1": 60.0,
    "radio.ble.v1": 60.0,
    "radio.wifi.v1": 60.0,
    "radio.csi.v1": 60.0,
    "activity.motion.v1": 60.0,
    "ble.discovery.v1": 60.0,
    "ble.presence.v1": 60.0,
    "ble.proximity.v1": 60.0,
    "location.geo.v1": 60.0,
    "net.link.v1": 60.0,
    # Estimator state snapshots are written every few seconds; one per
    # minute retains the trajectory without filling the table.
    "context.state.v1": 60.0,
    # Node context uplink — nodes default to 60s; this floor protects the
    # table from misconfigured fast uplinks.
    "context.descriptors.v1": 10.0,
}
# Event-time buckets (not a latest timestamp): late offline data can fill
# historical buckets without being discarded because a newer sample arrived.
_evidence_last_write: OrderedDict = OrderedDict()
_evidence_sample_lock = Lock()
_EVIDENCE_CACHE_MAX = 100_000


def _evidence_bucket(user_id: int, key: str, device_id: str,
                     timestamp: float, subject: str = ""):
    interval = EVIDENCE_SAMPLE_INTERVAL_S.get(key)
    if interval is None or not math.isfinite(timestamp):
        return None
    return (user_id, key, device_id, subject or "", math.floor(timestamp / interval))


def evidence_sample_ok(user_id: int, key: str, device_id: str,
                       timestamp: float, subject: str = "") -> bool:
    """Reserve one sample per event-time bucket; bounded process-local cache."""
    k = _evidence_bucket(user_id, key, device_id, timestamp, subject)
    if k is None:
        return True
    with _evidence_sample_lock:
        if k in _evidence_last_write:
            _evidence_last_write.move_to_end(k)
            return False
        _evidence_last_write[k] = timestamp
        while len(_evidence_last_write) > _EVIDENCE_CACHE_MAX:
            _evidence_last_write.popitem(last=False)
        return True


def evidence_sample_release(user_id: int, key: str, device_id: str,
                            timestamp: float, subject: str = "") -> None:
    """A rejected/rolled-back row must not reserve a bucket indefinitely."""
    k = _evidence_bucket(user_id, key, device_id, timestamp, subject)
    with _evidence_sample_lock:
        if k is not None and _evidence_last_write.get(k) == timestamp:
            _evidence_last_write.pop(k, None)


def apply_evidence_items(db: Session, user_id: int,
                         items: List[Any]) -> List[ContextEvidence]:
    """Insert evidence rows with external_id idempotency — shared by
    the REST endpoint and context-form submissions."""
    out = []
    reservations = []
    validated = [EvidenceIn(**raw) for raw in items]
    try:
        for ev in validated:
            ts = ev.timestamp if ev.timestamp is not None else time.time()
            if not math.isfinite(ts) or ts <= 0:
                raise HTTPException(status_code=422, detail="invalid evidence timestamp")
            if ev.external_id:
                existing = db.query(ContextEvidence).filter(
                    ContextEvidence.user_id == user_id,
                    ContextEvidence.external_id == ev.external_id).first()
                if existing is not None:
                    out.append(existing)  # idempotent retry — return original
                    continue
            args = (user_id, ev.key, ev.device_id or "", ts)
            if not evidence_sample_ok(*args):
                continue
            reservations.append(args)
            row = ContextEvidence(
                user_id=user_id,
                external_id=ev.external_id or None,
                evidence_key=ev.key,
                value=json.dumps(ev.value),
                timestamp=ts,
                source_id=ev.source_id or None,
                device_id=ev.device_id or None,
                prediction_id=ev.prediction_id or None,
                observation_id=ev.observation_id or None,
                model_id=ev.model_id or None,
                model_version=ev.model_version or None,
                confidence=ev.confidence,
                execution_class=ev.execution_class or None,
                provenance=json.dumps(ev.provenance or {}))
            db.add(row)
            out.append(row)
        db.commit()
    except Exception:
        db.rollback()
        for args in reservations:
            evidence_sample_release(*args)
        raise
    for row in out:
        db.refresh(row)
    return out


@router.get("/evidence")
async def list_evidence(
    key: Optional[str] = None,
    source_id: Optional[str] = None,
    since: Optional[float] = None,
    limit: int = Query(default=200, le=1000),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    q = db.query(ContextEvidence).filter(
        ContextEvidence.user_id == current_user.userId)
    if key:
        q = q.filter(ContextEvidence.evidence_key == key)
    if source_id:
        q = q.filter(ContextEvidence.source_id == source_id)
    if since:
        q = q.filter(ContextEvidence.timestamp >= since)
    rows = q.order_by(ContextEvidence.timestamp.desc()).limit(limit).all()
    return {"evidence": [r.to_dict() for r in rows]}


# ---------------------------------------------------------------------------
# State + events
# ---------------------------------------------------------------------------

@router.get("/state")
async def get_state(
    key: Optional[str] = None,
    entity_id: Optional[str] = None,
    active_only: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    q = db.query(ContextState).filter(
        ContextState.user_id == current_user.userId)
    if key:
        q = q.filter(ContextState.state_key == key)
    if entity_id is not None:
        q = q.filter(ContextState.entity_id == entity_id)
    if active_only:
        now = time.time()
        q = q.filter((ContextState.valid_until.is_(None)) |
                     (ContextState.valid_until > now))
    return {"states": [s.to_dict() for s in
                       q.order_by(ContextState.state_key).all()]}


@router.post("/state")
async def upsert_state(
    body: StateIn,
    current_user: User = Depends(get_scoped_principal("context:write")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Upsert an estimator's derived state; emits a ContextEvent on change.

    ``since`` resets on every actual value transition and is preserved when
    the value is unchanged. Transition semantics are generic — the store
    knows changed/unchanged; estimators may supply ``transition``
    (entered|exited|changed) for schema-aware event typing.
    """
    state = apply_state(db, current_user.userId, body)
    return state.to_dict()


def apply_state(db: Session, user_id: int,
                body: StateIn) -> ContextState:
    """State upsert + transition event + automation evaluation — the
    same path the REST endpoint uses, callable by the context-form
    submission pipeline."""
    now = time.time()
    entity_id = body.entity_id or ""
    if body.evidence_ids:
        try:
            wanted = {int(e) for e in body.evidence_ids}
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=422,
                detail="evidence_ids must reference evidence row ids")
        found = {row.id for row in db.query(ContextEvidence.id).filter(
            ContextEvidence.user_id == user_id,
            ContextEvidence.id.in_(wanted)).all()}
        missing = sorted(wanted - found)
        if missing:
            raise HTTPException(
                status_code=422,
                detail={"error": "unknown evidence_ids",
                        "missing": [str(m) for m in missing]})
    state = db.query(ContextState).filter(
        ContextState.user_id == user_id,
        ContextState.state_key == body.key,
        ContextState.entity_id == entity_id).first()
    # Confirmed-fact precedence: a live confirmed state blocks inferred
    # overwrites until it expires (valid_until) or a confirmed write
    # supersedes it. Expired confirmed states are fair game again.
    if (state is not None
            and (state.valid_until is None or state.valid_until > now)
            and is_confirmed_source(state.estimator or "")
            and not is_confirmed_source(body.estimator)):
        raise _confirmed_conflict(
            "state is user-confirmed and still valid",
            key=body.key, entity_id=entity_id)
    previous = None
    event_type = ""
    if state is None:
        state = ContextState(
            user_id=user_id, state_key=body.key,
            entity_id=entity_id, since=body.since if body.since is not None else now)
        db.add(state)
        event_type = body.transition if body.transition in _TRANSITION_TYPES else "entered"
    else:
        previous = json.loads(state.value) if state.value else None
        if previous != body.value:
            event_type = (body.transition
                          if body.transition in _TRANSITION_TYPES else "changed")
            state.since = body.since if body.since is not None else now
        # unchanged value → no transition, ``since`` preserved
    state.value = json.dumps(body.value)
    state.confidence = body.confidence
    state.valid_until = body.valid_until
    state.evidence_ids = json.dumps(body.evidence_ids or [])
    state.estimator = body.estimator or state.estimator
    db.commit()
    db.refresh(state)

    event = None
    if event_type:
        event = ContextEvent(
            user_id=user_id, event_key=body.key,
            event_type=event_type, entity_id=entity_id or None,
            state_id=str(state.id), value=json.dumps(body.value),
            previous_value=json.dumps(previous),
            confidence=body.confidence, timestamp=now,
            provenance=json.dumps({"estimator": body.estimator}))
        db.add(event)
        db.commit()
        db.refresh(event)

    # Event-driven automation (§17): a context transition evaluates the
    # user's rules immediately — no manual /automation/evaluate call and
    # no control surface required. Dispatch failures degrade to queued
    # ActionRequests; they never fail the state write.
    if event is not None:
        try:
            from server.automation import evaluate_user_rules
            evaluate_user_rules(db, user_id, trigger={
                "state_id": state.id, "event_id": event.id,
                "state": state.to_dict()})
        except Exception:
            logger.exception("automation evaluation failed for state %s",
                             state.id)
    return state


@router.get("/events")
async def list_events(
    key: Optional[str] = None,
    since: Optional[float] = None,
    limit: int = Query(default=200, le=1000),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    q = db.query(ContextEvent).filter(
        ContextEvent.user_id == current_user.userId)
    if key:
        q = q.filter(ContextEvent.event_key == key)
    if since:
        q = q.filter(ContextEvent.timestamp >= since)
    rows = q.order_by(ContextEvent.timestamp.desc()).limit(limit).all()
    return {"events": [r.to_dict() for r in rows]}


@router.get("/snapshot")
async def context_snapshot(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Current context: live entities + relationships valid now +
    non-expired states. History is available via the list endpoints."""
    uid = current_user.userId
    now = time.time()
    entities = db.query(ContextEntity).filter(
        ContextEntity.user_id == uid,
        ContextEntity.retired_at.is_(None)).all()
    rels = db.query(ContextRelationship).filter(
        ContextRelationship.user_id == uid,
        ContextRelationship.valid_from <= now,
        (ContextRelationship.valid_until.is_(None)) |
        (ContextRelationship.valid_until > now)).all()
    states = db.query(ContextState).filter(
        ContextState.user_id == uid,
        (ContextState.valid_until.is_(None)) |
        (ContextState.valid_until > now)).all()
    rels = [r for r in rels if not (
        (r.predicate == "located_in" and r.subject == r.object) or
        (r.predicate == "located_in" and r.subject.startswith("device:")
         and r.source == "assumption"))]
    return {
        "entities": [e.to_dict() for e in entities],
        "relationships": [r.to_dict() for r in rels],
        "states": [s.to_dict() for s in states],
        "generated_at": time.time(),
    }
