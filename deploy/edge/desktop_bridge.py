#!/usr/bin/env python3
"""Broker bridge: registers a local screen-control API as a remote-desktop
host on the edge brain, so `desktop` task steps get screen observations and
mouse/keyboard input without another session.

The control API contract is platform-neutral: GET /frame.png and POST /input
with ops move/button/click/scroll/key where "key" takes a native key code for
the host platform (see platform_keys.py). On this machine that API is
thoth-vnc's :5901 (mutter RemoteDesktop, X keysyms); a macOS host would expose
CGKeyCode and a Windows host VK codes — the broker wire format is always evdev.
"""
import io
import json
import os
import sys
import time
import urllib.request
import urllib.error

from platform_keys import table_for, buttons_for

BRAIN = os.getenv("THOTH_BRAIN_API", "http://127.0.0.1:18000").rstrip("/")
VNC = os.getenv("THOTH_VNC_API", "http://127.0.0.1:5901").rstrip("/")
KEY = os.getenv("THOTH_EDGE_ACCESS_KEY", "")
SCALE = float(os.getenv("THOTH_BRIDGE_SCALE", "1"))
FPS = float(os.getenv("THOTH_BRIDGE_FPS", "2"))
PLATFORM = os.getenv("THOTH_HOST_PLATFORM", "linux")

# evdev wire codes -> native codes for this host's injector.
EVDEV_KEYSYM = table_for(PLATFORM)
EVDEV_BUTTON = buttons_for(PLATFORM)

SCREEN_W, SCREEN_H = 1, 1


def req(method, url, token="", body=None, headers=None, timeout=10, binary=False):
    h = dict(headers or {})
    data = body
    if isinstance(body, (dict, list)):
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    if token:
        h["Authorization"] = "Bearer " + token
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
    return raw if binary else (json.loads(raw) if raw else {})


def sign_in():
    while True:
        try:
            out = req("POST", BRAIN + "/v1/edge/session", body={"secret": KEY})
            return out["access_token"]
        except Exception as e:
            print("sign-in failed:", e, file=sys.stderr)
            time.sleep(5)


def register(token):
    while True:
        try:
            out = req("POST", BRAIN + "/v1/edge/remote-desktop/host",
                      token, {"control": True, "agent": True})
            print("host registered")
            return out["host_token"]
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise
            # 409: a stale lease is still held — it expires within LEASE seconds.
            print("register:", e.code, e.read()[:200], file=sys.stderr)
            time.sleep(8)
        except Exception as e:
            print("register:", e, file=sys.stderr)
            time.sleep(8)


def screen_size():
    """Full-resolution screen size from the control API (cached per session)."""
    while True:
        try:
            out = req("GET", VNC + "/screen", timeout=5)
            return out["width"], out["height"]
        except Exception as e:
            print("screen:", e, file=sys.stderr)
            time.sleep(2)


def jpeg_frame():
    from PIL import Image
    png = req("GET", VNC + "/frame.png", binary=True, timeout=15)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    if SCALE != 1:
        img = img.resize((int(img.width / SCALE), int(img.height / SCALE)),
                         Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def vnc_input(command):
    kind = command.get("kind")
    try:
        if kind == "move":
            # broker x/y are normalized 0..1; the injector wants native pixels
            w, h = SCREEN_W, SCREEN_H
            op = {"op": "move", "x": command["x"] * w, "y": command["y"] * h}
        elif kind == "button":
            op = {"op": "button", "button": EVDEV_BUTTON.get(command.get("code")),
                  "pressed": bool(command.get("down"))}
            if op["button"] is None:
                return
        elif kind == "key":
            keysym = EVDEV_KEYSYM.get(command.get("code"))
            if keysym is None:
                return
            op = {"op": "key", "keysym": keysym, "pressed": bool(command.get("down"))}
        elif kind == "wheel":
            axis, steps = (0, command.get("dy", 0)) if command.get("dy") else (1, command.get("dx", 0))
            if not steps:
                return
            op = {"op": "scroll", "axis": axis, "steps": steps}
        else:
            return
        req("POST", VNC + "/input", body=op, timeout=5)
    except Exception as e:
        print("input dropped:", command, e, file=sys.stderr)


def main():
    global SCREEN_W, SCREEN_H
    if not KEY:
        sys.exit("THOTH_EDGE_ACCESS_KEY is required")
    while True:
        token = sign_in()
        try:
            host_token = register(token)
        except urllib.error.HTTPError:
            continue
        SCREEN_W, SCREEN_H = screen_size()
        last_frame = 0.0
        try:
            while True:
                now = time.time()
                if now - last_frame >= 1 / FPS:
                    last_frame = now
                    try:
                        req("POST", BRAIN + "/v1/edge/remote-desktop/host/frame",
                            token, body=jpeg_frame(),
                            headers={"X-Thoth-Host": host_token,
                                     "Content-Type": "image/jpeg"}, timeout=15)
                    except urllib.error.HTTPError as e:
                        if e.code in (401, 403):
                            raise
                        print("frame:", e.code, file=sys.stderr)
                    except Exception as e:
                        print("frame:", e, file=sys.stderr)
                try:
                    state = req("GET", BRAIN + "/v1/edge/remote-desktop/host",
                                token, headers={"X-Thoth-Host": host_token}, timeout=10)
                    for command in state.get("commands") or []:
                        vnc_input(command)
                except urllib.error.HTTPError as e:
                    if e.code in (401, 403):
                        raise
                    print("poll:", e.code, file=sys.stderr)
                except Exception as e:
                    print("poll:", e, file=sys.stderr)
                time.sleep(0.2)
        except urllib.error.HTTPError:
            time.sleep(3)  # sign-in or lease expired — start over


if __name__ == "__main__":
    main()
