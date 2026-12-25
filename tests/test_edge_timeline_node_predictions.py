import json

from server.v1.edge_timeline import _node_prediction


def wrap(pred):
    return json.dumps({"value": pred, "units": None})


def test_radar_presence_becomes_occupancy_lane():
    kind, label, detail = _node_prediction("zone.presence.v1", wrap({
        "task": "presence", "label": "occupied", "confidence": 0.82, "model": "presence-snr@1",
        "scores": {"L": -1.2, "M": 0.4, "R": 4.9},
        "meta": {"direction": "R", "snr_db": {"R": 7.9}, "calibrated": True}}))
    assert (kind, label) == ("occupancy", "Room occupied")
    assert detail["direction"] == "R" and detail["model"] == "presence-snr@1"
    assert _node_prediction("zone.presence.v1", wrap({"label": "empty"}))[1] == "Room empty"


def test_unknown_and_non_prediction_rows_are_not_projected():
    assert _node_prediction("zone.presence.v1", wrap({"label": "unknown"})) is None
    assert _node_prediction("zone.zone.v1", wrap({"label": "EMPTY"})) is None
    assert _node_prediction("zone.zone.v1", wrap({"label": "UNKNOWN"})) is None
    assert _node_prediction("ble.rssi.v1", wrap({"label": "x"})) is None
    assert _node_prediction("zone.presence.v1", "not json") is None


def test_zone_and_activity_labels_are_readable():
    assert _node_prediction("zone.zone.v1", wrap({"label": "R_NEAR"}))[:2] == ("location", "Room zone · Right near")
    assert _node_prediction("activity.har.v1", wrap({"label": "sitting", "subject": "watch"}))[:2] == ("activity", "Sitting")


def test_raw_high_rate_schemas_do_not_land_on_timeline():
    import types

    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from server.db import Base
    from server.v1.edge_timeline import ObservationRow, record_node_evidence

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = Session(engine)
    session.execute(text(
        "CREATE TABLE app_doc (user_id INTEGER, kind VARCHAR(64), doc_id VARCHAR(64), body TEXT)"))

    def row(i, schema, value):
        return types.SimpleNamespace(
            id=i, timestamp=1759612345.0, evidence_key=schema, value=value,
            device_id="dev-uuid", confidence=None, source_id="ble:hci0")

    try:

        record_node_evidence(session, 1, [
            row(1, "ble.rssi.v1", '{"value":{"rssi_dbm":-70}}'),
            row(2, "zone.presence.v1", wrap({"label": "occupied", "model": "presence-snr@1"})),
            row(3, "context.state.v1", '{"value":{"x":1}}'),
            row(4, "imu.window.v1", '{"value":{"rms":0.2}}'),
        ])
        kinds = sorted(r.body["kind"] for r in session.query(ObservationRow).all())
        assert kinds == ["occupancy", "physical"]
    finally:
        session.close()
        engine.dispose()


def test_room_projection_keeps_raw_evidence_and_distinct_rooms():
    from server.v1.radar_timeline import project
    def prediction(second, value, room='Room1'):
        zone = value == 'R_FAR'
        return dict(id='node:'+str(second),ts=f'2026-12-01T12:00:{second:02d}+00:00',device=room,
                    kind='location' if zone else 'occupancy',label=value,
                    detail=json.dumps(dict(label=value,model='zone-snr@1' if zone else 'presence-rf-radar@3',
                                 scores={'L':1,'M':3,'R':3.01},range_m=2.8,confidence=.85)))
    events = [prediction(1,'occupied'),prediction(2,'empty'),prediction(3,'occupied'),
              prediction(4,'R_FAR'),prediction(5,'empty','Other')]
    raw = json.dumps(events)
    shown = project(events[::-1])
    assert len(shown) == 3 and json.dumps(events) == raw
    assert [x['label'] for x in shown] == ['empty','Middle–right · 2.8 m','occupied']
    assert project(events+[prediction(7,'empty')])[0]['label']=='empty'
    assert all(x['kind'] != 'location' for x in project(events+[prediction(7,'empty')]))



def test_full_day_keeps_coverage_and_reports_both_limits(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from fastapi import Response
    from server.v1 import edge_timeline as et
    now = datetime(2026, 12, 24, 23, 59, tzinfo=timezone.utc)
    events = [{"id": f"{m}:{i}", "ts": (now-timedelta(minutes=m)).isoformat()}
              for m in range(1440) for i in range(5)]
    counts = [(now-timedelta(minutes=m), 5) for m in range(1440)]
    monkeypatch.setattr(et, "clock", lambda: now)
    monkeypatch.setattr(et, "require_owner", lambda *args: None)
    monkeypatch.setattr(et, "report_config", lambda *args: {"interval_minutes": 10})
    monkeypatch.setattr(et, "observations", lambda db, owner, start, end, n: events[:n])
    db = SimpleNamespace(execute=lambda *a: SimpleNamespace(all=lambda: counts),
                         scalars=lambda *a: SimpleNamespace(all=lambda: []))
    def read():
        return et.timeline(Response(), minutes=1440, end=None, user=SimpleNamespace(userId="me"), db=db)
    result = read()
    assert not result["truncated"]
    assert all(m["observation_count"] == 5 for m in result["minutes"])
    counts[0] = (now, 30001)
    assert read()["truncated"]
    counts[0] = (now, 5)
    events.extend(events[:5000])
    capped = read()
    assert capped["truncated"]
    assert sum(m["observation_count"] for m in capped["minutes"]) == 11520
    assert et._timeline_limit(60) == 5000
