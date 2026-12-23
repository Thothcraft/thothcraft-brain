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
