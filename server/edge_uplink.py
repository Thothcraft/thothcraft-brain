"""Edge Brain → cloud uplink daemon.

Holds a persistent outbound WebSocket to the cloud Brain's node channel
(``/v1/node/ws``) and serves this Brain's local API through it. Once the
device is paired, an owner reaches every local endpoint from any network via
``POST {cloud}/v1/nodes/{device_id}/api {method, path, body}`` — no inbound
ports, no private IP.

Pairing (first run, or after a revoked credential): the daemon calls
``/api/device/pairing/start``, writes the 8-character claim code only to ``THOTH_PAIRING_CODE_FILE`` for the local dashboard /
printed-label flow, then polls ``/api/device/pairing/status`` until the
owner claims the code in the app. The resulting device JWT is stored in
``THOTH_UPLINK_STATE`` (0600) and survives restarts.

Env:
  THOTH_CLOUD_URL          cloud Brain base URL   (default https://api.thothcraft.com)
  THOTH_EDGE_LOCAL_URL     local Brain base URL   (default http://127.0.0.1:8000)
  THOTH_EDGE_ACCESS_KEY    local Brain key used to mint the local session
  THOTH_UPLINK_STATE       state file             (default /data/uplink-state.json)
  THOTH_PAIRING_CODE_FILE  where the claim code is published for the user
  THOTH_DEVICE_NAME        device display name    (default thoth-edge-<host>)
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import socket
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

import requests
import websockets

logger = logging.getLogger("edge-uplink")

CLOUD_URL = os.getenv("THOTH_CLOUD_URL", "https://api.thothcraft.com").rstrip("/")
LOCAL_URL = os.getenv("THOTH_EDGE_LOCAL_URL", "http://127.0.0.1:8000").rstrip("/")
ACCESS_KEY = os.getenv("THOTH_EDGE_ACCESS_KEY", "").strip()
STATE_FILE = Path(os.getenv("THOTH_UPLINK_STATE", "/data/uplink-state.json"))
CODE_FILE = Path(
    os.getenv(
        "THOTH_PAIRING_CODE_FILE",
        str(STATE_FILE.parent / "pairing-code.txt")))
DEVICE_NAME = os.getenv(
    "THOTH_DEVICE_NAME") or f"thoth-edge-{socket.gethostname()[:24]}"
DEVICE_ID_OVERRIDE = os.getenv("THOTH_DEVICE_ID", "").strip()

PAIRING_POLL_S = 3.0
SESSION_TTL_S = 10 * 3600        # re-mint the 12h local session well early
REQUEST_TIMEOUT_S = 25           # under the cloud's NODE_API_TIMEOUT_S (30s)
BACKOFF_MAX_S = 60.0
MDNS_PORT = int(os.getenv("THOTH_MDNS_PORT", os.getenv("THOTH_EDGE_PORT", "18000")))


# ---------------------------------------------------------------------------
# mDNS advertisement — the app finds headless brains on the LAN without the
# user ever typing an IP. The TXT record carries the pairing state, so a
# browsing app learns only a public identifier and pairing status.
# ---------------------------------------------------------------------------

class _MdnsAdvertiser:
    SERVICE = "_thothcraft._tcp.local."

    def __init__(self) -> None:
        self._zc = None
        self._info = None
        try:
            from zeroconf import IPVersion, ServiceInfo, Zeroconf  # noqa
            from zeroconf.asyncio import AsyncZeroconf
            self._ok = True
        except ImportError:
            self._ok = False

    @property
    def enabled(self) -> bool:
        return self._ok and os.getenv("THOTH_MDNS", "1") != "0"

    async def start(self) -> None:
        if not self.enabled:
            logger.info("[uplink] mDNS disabled or zeroconf missing")
            return
        from zeroconf import IPVersion, ServiceInfo
        from zeroconf.asyncio import AsyncZeroconf
        self._zc = AsyncZeroconf(ip_version=IPVersion.V4Only)
        host = socket.gethostname().split(".")[0] or "thoth-edge"
        self._host = host
        self._ServiceInfo = ServiceInfo
        await self._publish()

    async def _publish(self, device_id: Optional[str] = None,
                       paired: bool = False) -> None:
        if self._zc is None:
            return
        name = f"{DEVICE_NAME}.{self.SERVICE}"
        props = {
            "device_id": device_id or "",
            "paired": "1" if paired else "0",
            "v": "1",
        }
        info = self._ServiceInfo(
            self.SERVICE, name, port=MDNS_PORT,
            properties=props, server=f"{self._host}.local.")
        if self._info is not None:
            await self._zc.async_unregister_service(self._info)
        try:
            await self._zc.async_register_service(info, allow_name_change=True)
        except Exception as exc:
            logger.warning("[uplink] mDNS register failed: %s", exc)
            return
        self._info = info
        logger.info("[uplink] mDNS %s → :%d %s", name, MDNS_PORT, props)

    async def stop(self) -> None:
        if self._zc is not None:
            if self._info is not None:
                await self._zc.async_unregister_service(self._info)
            await self._zc.async_close()
            self._zc = None
            self._info = None


def _load_state() -> Dict[str, Any]:
    try:
        doc = json.loads(STATE_FILE.read_text())
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}


def _private_write(path: Path, text: str) -> None:
    import tempfile
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    Path(tmp.name).replace(path)


def _save_state(doc: Dict[str, Any]) -> None:
    _private_write(STATE_FILE, json.dumps(doc, indent=2))


def _post(path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    resp = requests.post(
        f"{CLOUD_URL}{path}", json=payload, timeout=15)
    if resp.status_code >= 400:
        raise RuntimeError(f"{path} -> {resp.status_code}: {resp.text[:200]}")
    return resp.json()


def _publish_code(code: str, device_id: str, expires_in: int) -> None:
    text = (
        f"Thothcraft Edge Brain pairing\n"
        f"  device: {device_id}\n"
        f"  code:   {code}\n"
        f"  valid:  {expires_in}s — claim it in the Thothcraft app\n")
    try:
        _private_write(CODE_FILE, text)
    except OSError as exc:
        logger.warning("[uplink] could not write %s: %s", CODE_FILE, exc)
    logger.info("[uplink] Setup code ready on the local console for %ss", expires_in)


def _start_pairing(state: Dict[str, Any]) -> Dict[str, Any]:
    raw_id = state.get("device_id") or DEVICE_ID_OVERRIDE or uuid.uuid4().hex
    resp = _post("/api/device/pairing/start", {
        "device_id": raw_id,
        "device_name": DEVICE_NAME,
        "device_type": "edge-brain",
        "hardware_info": {
            "host": socket.gethostname(),
            "platform": sys.platform,
        },
    })
    state["device_id"] = resp["device_id"]
    state["pairing_secret"] = resp["pairing_secret"]
    state.pop("last_code", None)
    state.pop("access_token", None)
    _save_state(state)
    _publish_code(
        resp["code"], resp["device_id"], int(resp.get("expires_in", 600)))
    return state


async def _ensure_pairing(state: Dict[str, Any],
                          mdns: "_MdnsAdvertiser") -> Dict[str, Any]:
    """Resolve a device JWT — resuming a pending pairing when possible."""
    if state.get("access_token") and state.get("device_id"):
        await mdns._publish(device_id=state["device_id"], paired=True)
        return state
    if not state.get("pairing_secret"):
        state = _start_pairing(state)
    # Discovery never carries a credential.
    await mdns._publish(
        device_id=state.get("device_id"))
    while True:
        try:
            resp = await asyncio.to_thread(
                requests.get,
                f"{CLOUD_URL}/api/device/pairing/status",
                headers={"X-Pairing-Secret": state["pairing_secret"]},
                timeout=15, allow_redirects=False)
        except Exception as exc:
            logger.warning("[uplink] pairing status poll failed: %s", exc)
            await asyncio.sleep(PAIRING_POLL_S)
            continue
        if resp.status_code == 404:
            # Pairing row vanished (expired/cleaned) — start a fresh one.
            logger.info("[uplink] pairing session gone; starting a new one")
            state.pop("pairing_secret", None)
            state = _start_pairing(state)
            await mdns._publish(
                device_id=state.get("device_id"))
            continue
        if resp.status_code == 410:
            logger.info("[uplink] pairing code expired; starting a new one")
            state.pop("pairing_secret", None)
            state = _start_pairing(state)
            await mdns._publish(
                device_id=state.get("device_id"))
            continue
        if resp.status_code >= 500:
            logger.warning("[uplink] pairing status %s; retrying",
                           resp.status_code)
            await asyncio.sleep(PAIRING_POLL_S)
            continue
        if resp.status_code != 200:
            logger.warning("[uplink] pairing status %s: %s",
                           resp.status_code, resp.text[:200])
            await asyncio.sleep(PAIRING_POLL_S)
            continue
        doc = resp.json()
        if doc.get("status") == "paired" and doc.get("access_token"):
            binding = doc.get("google_binding")
            if binding is not None:
                if (not CLOUD_URL.startswith("https://") or not isinstance(binding, str)
                        or not re.fullmatch("[0-9a-f]{64}", binding)):
                    raise RuntimeError("Invalid Google owner binding")
                pin = STATE_FILE.parent / "paired-google-owner"
                if pin.exists() and pin.read_text().strip() != binding:
                    raise RuntimeError("Owner changed. Reset pairing locally before transferring this Brain.")
                _private_write(pin, binding)
            state["access_token"] = doc["access_token"]
            state.pop("pairing_secret", None)
            _save_state(state)
            try:
                _private_write(CODE_FILE,
                    f"paired — device {state['device_id']}\n")
            except OSError:
                pass
            logger.info("[uplink] paired as %s (%s)",
                        doc.get("device_name"), state["device_id"])
            await mdns._publish(device_id=state["device_id"], paired=True)
            return state
        await asyncio.sleep(PAIRING_POLL_S)


def _mint_session() -> str:
    resp = requests.post(
        f"{LOCAL_URL}/v1/edge/session",
        json={"secret": ACCESS_KEY}, timeout=10)
    resp.raise_for_status()
    return resp.json()["access_token"]


class _LocalProxy:
    """Forwards tunnel api_requests into the local Brain with a local session."""

    def __init__(self) -> None:
        self._session_token: Optional[str] = None
        self._session_at = 0.0

    def _token(self) -> str:
        if not self._session_token or time.time() - self._session_at > SESSION_TTL_S:
            self._session_token = _mint_session()
            self._session_at = time.time()
        return self._session_token

    def _call(self, method: str, path: str, body: Any,
              token: Optional[str]) -> requests.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        kwargs: Dict[str, Any] = {"headers": headers,
                                  "timeout": REQUEST_TIMEOUT_S}
        if body is not None:
            kwargs["json"] = body
        return requests.request(
            method, f"{LOCAL_URL}{path}", **kwargs)

    async def handle(self, frame: Dict[str, Any]) -> Dict[str, Any]:
        method = str(frame.get("method") or "GET").upper()
        path = str(frame.get("path") or "/")
        body = frame.get("body")
        try:
            resp = await asyncio.to_thread(
                self._call, method, path, body,
                self._token() if ACCESS_KEY else None)
            if resp.status_code == 401 and ACCESS_KEY:
                # Local session lapsed — re-mint once.
                self._session_token = None
                resp = await asyncio.to_thread(
                    self._call, method, path, body, self._token())
        except Exception as exc:
            return {
                "type": "api_response",
                "id": frame.get("id"),
                "status": 502,
                "body": {"detail": f"edge uplink local call failed: "
                                   f"{type(exc).__name__}"},
            }
        content_type = resp.headers.get("content-type", "")
        out: Dict[str, Any] = {
            "type": "api_response",
            "id": frame.get("id"),
            "status": resp.status_code,
        }
        if "application/json" in content_type:
            try:
                out["body"] = resp.json()
                return out
            except Exception:
                pass
        out["body_b64"] = base64.b64encode(resp.content).decode()
        out["content_type"] = content_type or "application/octet-stream"
        return out


async def _tunnel_loop(state: Dict[str, Any]) -> None:
    proxy = _LocalProxy()
    backoff = 1.0
    while True:
        url = (
            f"{CLOUD_URL.replace('http', 'ws', 1)}/v1/node/ws"
            f"?device_id={state['device_id']}&token={state['access_token']}")
        try:
            async with websockets.connect(
                    url, ping_interval=20, ping_timeout=30,
                    max_size=8 * 1024 * 1024) as ws:
                logger.info("[uplink] tunnel up → %s", CLOUD_URL)
                backoff = 1.0
                async for raw in ws:
                    try:
                        frame = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(frame, dict):
                        continue
                    ftype = frame.get("type")
                    if ftype == "api_request":
                        reply = await proxy.handle(frame)
                        await ws.send(json.dumps(reply))
                    elif ftype == "relay":
                        # The sealed E2E channel belongs to Room1; the edge
                        # brain answers with an explicit unsupported reply.
                        await ws.send(json.dumps({
                            "type": "relay_response",
                            "id": frame.get("id"),
                            "error": "e2e relay unsupported on edge brain"}))
        except websockets.exceptions.InvalidStatusCode as exc:
            code = getattr(exc.response, "status_code", None)
            logger.warning("[uplink] tunnel rejected (http %s); %s",
                           code, "re-pairing" if code in (401, 403)
                           else "retrying")
            if code in (401, 403):
                state.pop("access_token", None)
                _save_state(state)
                return  # caller re-enters pairing
        except Exception as exc:
            msg = str(exc)
            logger.warning("[uplink] tunnel down: %s", msg or type(exc).__name__)
            if "4401" in msg:
                state.pop("access_token", None)
                _save_state(state)
                return
        await asyncio.sleep(backoff)
        backoff = min(BACKOFF_MAX_S, backoff * 2)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    state = _load_state()
    if "last_code" in state:
        state.pop("last_code")
        if not state.get("access_token"):
            state.pop("pairing_secret", None)  # rotate previously advertised code
        _save_state(state)
    if CODE_FILE.exists():
        CODE_FILE.chmod(0o600)
    mdns = _MdnsAdvertiser()
    await mdns.start()
    try:
        while True:
            state = await _ensure_pairing(state, mdns)
            await _tunnel_loop(state)
            # Re-enter pairing after a dropped credential.
    finally:
        await mdns.stop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
