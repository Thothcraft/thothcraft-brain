"""Wearable link claims — phone-present / brain-when-away arbitration."""
import asyncio
import os
import types
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from server.db import Base, User
from server.edge import WearableClaimRequest, WearableClaimRow, wearable_claim, wearable_claims


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    s = Session(engine)
    try:
        yield s
    finally:
        s.close()
        engine.dispose()


def _request(key=None):
    return types.SimpleNamespace(
        headers={"X-Timeline-Key": key} if key is not None else {})


def _owner():
    return User(userId=1, username="o", email="o@x.invalid", hashed_password="x", role=0)


def test_claim_lifecycle(db):
    user = _owner()
    os.environ["THOTH_TIMELINE_INGEST_KEY"] = "k" * 40
    try:
        out = wearable_claim(WearableClaimRequest(device="ff:96:7e:5a:69:41", ttl_s=90), user, db)
        assert out["claimed"] is True
        claims = asyncio.run(wearable_claims(_request("k" * 40), db))["claims"]
        assert "FF:96:7E:5A:69:41" in claims  # MAC normalized
        assert claims["FF:96:7E:5A:69:41"]["holder"] == "phone"
        # ttl 0 releases — brainlink may reclaim
        out = wearable_claim(WearableClaimRequest(device="FF:96:7E:5A:69:41", ttl_s=0), user, db)
        assert out["claimed"] is False
        assert asyncio.run(wearable_claims(_request("k" * 40), db))["claims"] == {}
    finally:
        del os.environ["THOTH_TIMELINE_INGEST_KEY"]


def test_expired_claims_drop_out(db):
    db.add(WearableClaimRow(device="AA:BB:CC:DD:EE:FF", holder="phone",
                            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    db.commit()
    os.environ["THOTH_TIMELINE_INGEST_KEY"] = "k" * 40
    try:
        assert asyncio.run(wearable_claims(_request("k" * 40), db))["claims"] == {}
        assert db.query(WearableClaimRow).count() == 0  # swept
    finally:
        del os.environ["THOTH_TIMELINE_INGEST_KEY"]


def test_claims_reject_wrong_collector_key(db):
    os.environ["THOTH_TIMELINE_INGEST_KEY"] = "k" * 40
    try:
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc:
            asyncio.run(wearable_claims(_request("wrong-key-padding-to-32chars.."), db))
        assert exc.value.status_code == 401
    finally:
        del os.environ["THOTH_TIMELINE_INGEST_KEY"]
