from datetime import datetime, timedelta, timezone

import pytest

from server.v1 import local_activity


def test_room_predictions_preserves_time_and_model_provenance(monkeypatch):
    now = datetime.now(timezone.utc)
    row = {
        "id": "prediction-1",
        "device_id": "room-node",
        "label": "occupied",
        "task": "occupancy",
        "runtime_model_id": "radar",
        "confidence": 0.8,
        "timestamp": now.timestamp(),
    }

    def read(url, *, headers):
        assert url == "https://room.example/api/v1/predictions?limit=100"
        assert headers == {"Authorization": "Bearer test-secret"}
        return {"predictions": [
            row,
            {**row, "id": "stale", "timestamp": 1},
            {**row, "id": "future", "timestamp": (now + timedelta(days=1)).timestamp()},
            {**row, "device_id": ""},
        ]}

    monkeypatch.setattr(local_activity, "_json", read)
    assert local_activity.room_predictions("https://room.example/", now - timedelta(minutes=2), "test-secret") == [
        {
            "id": "room-prediction:prediction-1",
            "device": "room-node",
            "kind": "occupancy",
            "label": "occupied",
            "source_id": "radar",
            "confidence": 0.8,
            "ts": now.isoformat(),
        }
    ]


@pytest.mark.parametrize("url,token", [
    ("http://room.example", "example"),
    ("https://room.example", None),
    ("https://user@room.example", "example"),
])
def test_room_predictions_rejects_unsafe_authorization(monkeypatch, url, token):
    monkeypatch.setattr(local_activity, "_json", lambda *a, **kw: pytest.fail("Unexpected network request"))
    with pytest.raises(ValueError):
        local_activity.room_predictions(url, datetime.now(timezone.utc), token)
