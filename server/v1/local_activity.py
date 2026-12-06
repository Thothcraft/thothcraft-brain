"""Read local activity collectors without exposing their raw source records."""

import asyncio
import json
import os
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _json(url, *, headers=None, body=None):
    request = Request(url, headers=headers or {}, data=body)
    with build_opener(_NoRedirect()).open(request, timeout=3) as response:
        return json.loads(response.read(4 * 1024 * 1024))


def activitywatch(base, start):
    api = f"{base.rstrip('/')}/api/0"
    buckets = _json(f"{api}/buckets/")
    events = []
    for key, bucket in buckets.items():
        if bucket.get("type") != "currentwindow":
            continue
        query = urlencode({"start": start.isoformat(), "limit": 150})
        for event in _json(f"{api}/buckets/{quote(key, safe='')}/events?{query}"):
            app = event.get("data", {}).get("app")
            if not app or not event.get("timestamp"):
                continue
            events.append({
                "id": f"activitywatch:{key}:{event.get('id', event['timestamp'])}",
                "ts": event["timestamp"],
                "kind": "digital",
                "device": bucket.get("hostname") or "desktop",
                "label": str(app)[:160],
                "duration_s": event.get("duration", 0),
            })
    return events


def kismet(base, start, token):
    # Ask Kismet for time and PHY only. The timeline displays counts per minute.
    fields = ["kismet.device.base.last_time", "kismet.device.base.phyname"]
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Cookie"] = f"KISMET={token}"
    rows = _json(
        f"{base.rstrip('/')}/devices/views/all/last-time/{int(start.timestamp())}/devices.json",
        headers=headers,
        body=json.dumps({"fields": fields}).encode(),
    )
    counts = Counter()
    for row in rows:
        seen = row.get(fields[0])
        if isinstance(seen, (int, float)) and start.timestamp() <= seen:
            counts[int(seen) // 60 * 60, row.get(fields[1]) or "wireless"] += 1
    return [
        {
            "id": f"kismet:{minute}:{phy}",
            "ts": datetime.fromtimestamp(minute, timezone.utc).isoformat(),
            "kind": "wireless",
            "device": "Kismet",
            "label": f"{count} {phy} device{'s' if count != 1 else ''} observed",
        }
        for (minute, phy), count in counts.items()
    ]


async def collect_activity(start):
    sources = {
        "ActivityWatch": ("THOTH_ACTIVITYWATCH_URL", activitywatch, ()),
        "Kismet": ("THOTH_KISMET_URL", kismet, (os.getenv("THOTH_KISMET_TOKEN"),)),
    }

    async def collect(name, spec):
        variable, handler, args = spec
        base = os.getenv(variable)
        if not base:
            return name, "not_configured", []
        try:
            return name, "ok", await asyncio.to_thread(handler, base, start, *args)
        except (OSError, ValueError, TypeError, AttributeError):
            return name, "unavailable", []

    results = await asyncio.gather(*(collect(name, spec) for name, spec in sources.items()))
    return (
        [event for _, _, events in results for event in events],
        {name: status for name, status, _ in results},
    )
