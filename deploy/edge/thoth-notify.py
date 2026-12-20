#!/usr/bin/env python3
"""Host-side delivery for the central persona's `notify` events.

Follows /v1/thoth/events on the local Edge Brain and posts every notify event
targeted at `mobile` to each phone attached over ADB (USB or wireless
debugging) via Android's `cmd notification post` — no app install needed. A
watch paired to that phone (InfiniTime/Gadgetbridge, Wear OS) mirrors it.
Desktop and browser clients render their own; set THOTH_NOTIFY_DESKTOP=1 to
also raise a host notification with notify-send when no app is open.
"""
import json
import logging
import os
import shutil
import subprocess
import time
import urllib.request

BRAIN = os.getenv("THOTH_BRAIN_URL", "http://127.0.0.1:" + os.getenv("THOTH_EDGE_PORT", "18000"))
KEY = os.environ["THOTH_EDGE_ACCESS_KEY"]
ADB = shutil.which("adb") or os.path.expanduser("~/.local/bin/adb")
log = logging.getLogger("thoth-notify")


def token():
    req = urllib.request.Request(BRAIN + "/v1/edge/session", data=json.dumps({"secret": KEY}).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=10))["access_token"]


def phones():
    try:
        out = subprocess.run([ADB, "devices"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.split()[0] for line in out.splitlines()[1:] if line.strip().endswith("device")]


def deliver(event):
    data = event.get("data", {})
    title, body = data.get("title", "Thoth"), data.get("body", "")
    targets = data.get("targets", [])
    if "mobile" in targets or "watch" in targets:
        for serial in phones():
            subprocess.run([ADB, "-s", serial, "shell", "cmd", "notification", "post", "-S", "bigtext",
                            "-t", title, f"thoth{event['seq']}", body], capture_output=True, timeout=15)
            log.info("phone %s <- %s", serial, title)
    if os.getenv("THOTH_NOTIFY_DESKTOP") == "1" and "desktop" in targets and shutil.which("notify-send"):
        subprocess.run(["notify-send", "-a", "Thoth", title, body], timeout=10)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cursor = None
    while True:
        try:
            auth = {"Authorization": "Bearer " + token()}
            minted = time.time()
            if cursor is None:
                state = json.load(urllib.request.urlopen(urllib.request.Request(BRAIN + "/v1/thoth/state", headers=auth), timeout=10))
                cursor = state["seq"]
            stream = urllib.request.urlopen(urllib.request.Request(f"{BRAIN}/v1/thoth/events?after={cursor}", headers=auth), timeout=60)
            for raw in stream:
                line = raw.decode().strip()
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    cursor = event["seq"]
                    if event["type"] == "notify":
                        deliver(event)
                if time.time() - minted > 11 * 3600:
                    break
        except Exception as exc:
            log.warning("stream: %s", exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
