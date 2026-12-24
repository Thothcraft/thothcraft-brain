#!/usr/bin/env python3
"""Broker bridge: registers thoth-vnc's :5901 control API as a remote-desktop
host on the edge brain, so `desktop` task steps get screen observations and
mouse/keyboard input without another session."""
import base64
import io
import json
import os
import sys
import time
import urllib.request
import urllib.error

BRAIN = os.getenv("THOTH_BRAIN_API", "http://127.0.0.1:18000").rstrip("/")
VNC = os.getenv("THOTH_VNC_API", "http://127.0.0.1:5901").rstrip("/")
KEY = os.getenv("THOTH_EDGE_ACCESS_KEY", "")
SCALE = int(os.getenv("THOTH_BRIDGE_SCALE", "1"))
FPS = float(os.getenv("THOTH_BRIDGE_FPS", "2"))

# evdev (linux input-event) code -> X keysym, US layout + special keys.
EVDEV_KEYSYM = {}
for chars, start in [("1234567890-=", 2), ("qwertyuiop[]", 16),
                     ("asdfghjkl;'`", 30), ("zxcvbnm,./", 44), ("\\", 43)]:
    for code, ch in enumerate(chars, start):
        EVDEV_KEYSYM[code] = ord(ch)
EVDEV_KEYSYM.update({
    1: 0xFF1B, 14: 0xFF08, 15: 0xFF09, 28: 0xFF0D, 29: 0xFFE3, 42: 0xFFE1,
    54: 0xFFE2, 56: 0xFFE9, 57: 0x20, 58: 0xFFE5, 96: 0xFF8D, 97: 0xFFE4,
    100: 0xFFEA, 102: 0xFF50, 103: 0xFF52, 104: 0xFF55, 105: 0xFF51,
    106: 0xFF53, 107: 0xFF4F, 108: 0xFF54, 109: 0xFF56, 110: 0xFF63,
    111: 0xFFFF, 125: 0xFFEB, 126: 0xFFEC, 127: 0xFF67,
})
for i in range(10):
    EVDEV_KEYSYM[59 + i] = 0xFFBE + i  # F1-F10
EVDEV_KEYSYM[87], EVDEV_KEYSYM[88] = 0xFFC8, 0xFFC9  # F11, F12

EVDEV_BUTTON = {272: 1, 274: 2, 273: 3}  # left, middle, right -> X buttons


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


def jpeg_frame():
    from PIL import Image
    png = req("GET", VNC + f"/frame.png?scale={SCALE}", binary=True, timeout=15)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def vnc_input(command):
    kind = command.get("kind")
    try:
        if kind == "move":
            op = {"op": "move", "x": command["x"], "y": command["y"]}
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
    if not KEY:
        sys.exit("THOTH_EDGE_ACCESS_KEY is required")
    while True:
        token = sign_in()
        try:
            host_token = register(token)
        except urllib.error.HTTPError:
            continue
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
