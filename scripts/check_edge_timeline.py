"""Smoke-check the live Edge timeline against a disposable local installation."""

import argparse
import base64
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("dotenv", type=Path)
    parser.add_argument("--require-device")
    parser.add_argument("--codex", action="store_true")
    options = parser.parse_args()
    assert urlsplit(options.url).hostname in {"127.0.0.1", "localhost"}
    settings = dict(line.split("=", 1) for line in options.dotenv.read_text().splitlines()
                    if "=" in line and not line.lstrip().startswith("#"))
    token = None

    def call(path, payload=None, headers=None, *, expected=200, raw=False):
        headers = dict(headers or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = Request(options.url.rstrip("/") + path,
                          json.dumps(payload).encode() if payload is not None else None,
                          headers)
        try:
            with urlopen(request, timeout=330 if raw else 15) as response:
                assert response.status == expected, response.status
                return response.read().decode() if raw else json.load(response)
        except HTTPError as error:
            if error.code != expected:
                raise
            return None

    path = "/v1/local/timeline"
    call(path, expected=401)
    token = call("/v1/edge/session", {"secret": settings["THOTH_EDGE_ACCESS_KEY"]})["access_token"]
    observed = call(path)
    assert len(observed["minutes"]) == 60, len(observed["minutes"])
    assert any(event["kind"] == "system" for row in observed["minutes"]
               for event in row["observations"])
    if options.require_device:
        assert any(event["device"] == options.require_device for row in observed["minutes"]
                   for event in row["observations"]), "Required device is absent"

    start = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=12)
    marker = "LANTERN-" + uuid.uuid4().hex[:6]
    fixture = {
        "id": str(uuid.uuid4()), "ts": start.isoformat(), "kind": "diagnostic",
        "device": "Timeline smoke test", "label": f"Synthetic late-arrival evidence marker {marker}",
    }
    headers = {"X-Timeline-Key": settings["THOTH_TIMELINE_INGEST_KEY"]}
    call(path + "/observations", {"observations": [fixture]}, {"X-Timeline-Key": "invalid"}, expected=401)
    call(path + "/observations", {"observations": [{**fixture, "ts": "2026-12-06T10:00:00"}]},
         headers, expected=422)
    assert call(path + "/observations", {"observations": [fixture]}, headers)["stored"] == 1
    assert call(path + "/observations", {"observations": [fixture]}, headers)["duplicates"] == 1
    prior = call(path + "?" + urlencode({"minutes": 1, "end": (start + timedelta(minutes=1)).isoformat()}))
    assert len(prior["minutes"]) == 1
    assert prior["minutes"][0]["status"] == "observed"
    assert sum(event["id"] == fixture["id"] for event in prior["minutes"][0]["observations"]) == 1
    assert len(prior["reports"]) == 1 and prior["reports"][0]["revision"] >= 1
    print("Edge timeline smoke passed: authorization, real system observations, UTC range, "
          "validation, idempotency, late-arrival visibility and report revision.")
    if options.codex:
        elapsed_from = time.monotonic()
        reply = call("/v2/messages?chat_session_id=timeline-smoke", {
            "text": "What is the exact evidence marker in the selected minute? Reply with the marker only.",
            "context": {
                "type": "timeline", "start_date": start.isoformat(),
                "end_date": (start + timedelta(minutes=1)).isoformat(),
            },
        }, raw=True)
        done = next((line for line in reply.splitlines() if line.startswith("done: ")), None)
        assert done is not None, "Local Codex chat did not complete"
        live_reply = json.loads(base64.b64decode(done.split()[1]))
        assert marker in live_reply["text"], "Local Codex chat did not use selected evidence"
        print(f"Selected-minute Codex chat passed in {time.monotonic() - elapsed_from:.1f}s", flush=True)
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            reports = call(path)["reports"]
            if any(report["status"] == "completed" and any(
                    item["id"] == fixture["id"] for item in report.get("evidence", [])
            ) for report in reports):
                print("Structured Codex report persisted with the expected observation provenance")
                break
            time.sleep(3)
        else:
            raise AssertionError("Structured report did not complete before the deadline")



if __name__ == "__main__":
    main()
