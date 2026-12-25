"""Project sparse Room1 transition events into a stable minute view without changing raw evidence."""
from collections import defaultdict
from datetime import datetime
import json
import math
from statistics import median


def project(rows, *, as_of=None, live=False):
    now = datetime.now().timestamp() if as_of is None else as_of
    out = []
    rooms = defaultdict(list)
    rows = list(rows)
    radar_devices = {e.get("device") for e in rows if e.get("kind") == "occupancy"
                     and str(e.get("id", "")).startswith("node:") and "presence-rf-radar@3" in str(e.get("detail"))}
    for event in rows:
        if event.get("kind") not in ("occupancy", "location") or not str(event.get("id", "")).startswith("node:"):
            out.append(event)
            continue
        try:
            detail = json.loads(event.get("detail") or "{}")
            if not isinstance(detail, dict):
                raise ValueError
            sensor = detail.get("model")
            stamp = datetime.fromisoformat(event["ts"]).timestamp()
        except (TypeError, ValueError, KeyError, OverflowError):
            out.append(event)
            continue
        if sensor in ("presence-rf-radar@3", "zone-snr@1", "zone-clf@1"):
            rooms[event["device"]].append((stamp, event, detail))
        elif event.get("device") not in radar_devices or (event.get("kind") != "occupancy" and event.get("label") != "location.geo.v1"):
            out.append(event)
    for stream in rooms.values():
        out.extend(_room(sorted(stream, key=lambda row: row[0]), now, live))
    return sorted(out, key=lambda event: event["ts"], reverse=True)


def _representative(samples, minute, now, live, previous=None):
    """Use time, not packet count, for a closed minute with multiple transitions.

    A fresh heartbeat can cover the seconds before the first transition.
    Never synthesize a reading or carry a state across a missing heartbeat.
    """
    end = (minute + 1) * 60
    if live or end > now or len(samples) == 1:
        return samples[-1]
    duration = defaultdict(float)
    for index, (stamp, _, detail) in enumerate(samples):
        stop = samples[index+1][0] if index + 1 < len(samples) else end
        duration[detail.get("label")] += stop - stamp
    if len(duration) == 1:
        return samples[-1]
    if previous and 0 < samples[0][0] - previous[0] <= 65:
        label = previous[2].get("label")
        if label in duration:
            duration[label] += samples[0][0] - minute * 60
    # Ties resolve to the most recent real observation. Always retain its
    # original timestamp, model output, confidence and event identity.
    return max(reversed(samples), key=lambda sample: duration[sample[2].get("label")])


def _room(stream, now, live):
    # Older nodes transmit only label changes and a 60 s heartbeat. The
    # short-gap time approximation below is never applied to raw model data.
    states = [x for x in stream if x[1]["kind"] == "occupancy"]
    by_minute, zones = defaultdict(list), defaultdict(list)
    for i, (ts, row, detail) in enumerate(states):
        if detail.get("label") == "empty" and 0 < i < len(states) - 1:
            prev, nxt = states[i-1], states[i+1]
            if (prev[2].get("label") == nxt[2].get("label") == "occupied"
                    and 0 < ts-prev[0] <= 65 and 0 < nxt[0]-ts < 1.95
                    and not detail.get("stabilized")):
                continue
        by_minute[int(ts//60)].append((ts, row, detail))
    for ts, row, detail in stream:
        if row["kind"] == "location":
            zones[int(ts//60)].append((ts, row, detail))
    last = previous = None
    for minute in sorted(set(by_minute) | set(zones)):
        if minute in by_minute:
            last = _representative(by_minute[minute], minute, now, live, previous)
            previous = by_minute[minute][-1]
            yield last[1]
        if not zones.get(minute) or (last and last[2].get("label") != "occupied"):
            continue
        samples = [x for x in zones[minute] if not last or x[0] >= last[0] - .3] or zones[minute][-1:]
        _, row, latest = samples[-1]
        if latest.get("localization") or latest.get("source") == "tracker" or latest.get("model") != "zone-snr@1":
            yield row
            continue
        def number(v):
            return isinstance(v, (float,int)) and math.isfinite(v)
        data = [d for _, _, d in samples[-9:] if isinstance(d.get("scores"),dict)
                and all(number(d["scores"].get(k)) for k in "LMR") and number(d.get("range_m"))]
        if not data:
            yield row
            continue
        strength = {k: median(x["scores"][k] for x in data) for k in "LMR"}
        a,b,c = sorted(strength, key=strength.get, reverse=True)
        weak = strength[a] - strength[b] < .35
        dist = median(x["range_m"] for x in data)
        part = a
        if weak:
            pair = "".join(k for k in "LMR" if k in (a,b))
            part = pair if pair in ("LM","MR") and strength[b]-strength[c] >= .35 else "ANY"
        side = {"L":"Left","M":"Middle","R":"Right","LM":"Left–middle","MR":"Middle–right","ANY":"Sector uncertain"}[part]
        band = "NEAR" if dist <= (latest.get("r_th_m") if number(latest.get("r_th_m")) else 1.5) else "FAR"
        conf = min(.49, latest.get("confidence") or 0) if weak and number(latest.get("confidence")) else row.get("confidence")
        payload = {**latest,"label":part+"_"+band,"range_m":round(dist,2),"scores":strength,
                   "confidence":conf,"sector_uncertain":weak,"localization":"median-v2"}
        yield {**row,"label":f"{side} · {dist:.1f} m","confidence":conf,
               "detail":json.dumps(payload,separators=(",",":"))}
