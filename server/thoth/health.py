"""Bounded, owner-only telemetry. No credentials, prompts or task outputs."""
import os
from pathlib import Path
import shutil
import time

START = time.monotonic()


def snapshot(rt):
    db = rt.store.db
    disk = shutil.disk_usage("/data" if Path("/data").exists() else "/")
    mem = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith(("MemTotal:", "MemAvailable:")):
                key, value, _ = line.split()
                mem[key.rstrip(":")] = int(value) // 1024
    except OSError:
        pass
    recent = db.execute("SELECT round(avg(json_extract(data,'$.duration_ms'))), count(*) "
                        "FROM events WHERE kind='turn.done' AND stamp>? AND json_extract(data,'$.duration_ms') IS NOT NULL",
                        (time.time() - 86400,)).fetchone()
    return {
        "presence": rt.state, "service_uptime_s": round(time.monotonic() - START),
        "cpu_count": os.cpu_count(), "load_1m": round(os.getloadavg()[0], 2),
        "memory_total_mib": mem.get("MemTotal"), "memory_available_mib": mem.get("MemAvailable"),
        "disk_free_gib": round(disk.free / 2**30, 1), "disk_total_gib": round(disk.total / 2**30, 1),
        "tasks": dict(db.execute("SELECT status,count(*) FROM tasks GROUP BY status")),
        "chat_ms_24h": recent[0], "measured_turns_24h": recent[1],
        "observations_24h": db.execute("SELECT count(*) FROM evidence WHERE stamp>?", (time.time()-86400,)).fetchone()[0],
        "model": os.getenv("THOTH_CHAT_MODEL") or "local", "active_turns": len(rt.conversation.active),
        "memory_enabled": rt.store.persona().memory_read,
    }
