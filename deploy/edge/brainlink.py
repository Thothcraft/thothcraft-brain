"""Brainlink — BLE commissioning peripheral for the edge brain.

Room nodes are BLE *centrals*: they scan for ``thothcraft-brain-*`` /
``thoth-brain*`` names, connect to this ``a0630100`` service, push
``{"ssid","psk","node":{device_id,name,ip,port}}`` to CONFIGURE
(``a0630101``), then wait for STATUS ``online`` and read NODE_INFO
(``a0630105``) to learn where the brain's HTTP API lives. See
``thothcraft-iot/docs/ble-contract.md``.

On hosts already on the LAN (gad-c, docker hosts) the write simply
records the sense partner and goes online — ``THOTH_BRAINLINK_APPLY_WIFI=1``
enables ``nmcli dev wifi connect`` for genuinely headless boxes.

Link state lands in ``brainlink.json`` which the brain's
``/v1/local/compute-link`` endpoint serves to the app.

Run:  uv run --with dbus-next --with bleak deploy/edge/brainlink.py

The daemon is also a *wearable host*: thoth-named wearables it sees
advertising (``thothcraft-watch-*``, ``thothBuds``, ``thoth`` /
``thothNecklace`` / ``omi``) get an auto-enrolled managed central link —
watch links subscribe IMU (stamped ``00030003`` preferred, raw
``00030002`` fallback) + neighbor-scan ``00040001``; others are
presence-only. Observations post to
``$THOTH_BRAIN_API/v1/local/timeline/observations`` under
``X-Timeline-Key: $THOTH_TIMELINE_INGEST_KEY`` — wearables appear in the
devices surface and their data lands upstream with no room node needed.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
log = logging.getLogger("brainlink")

BLUEZ = "org.bluez"
GATT_MANAGER = "org.bluez.GattManager1"
GATT_SERVICE = "org.bluez.GattService1"
GATT_CHAR = "org.bluez.GattCharacteristic1"
LE_ADV_MANAGER = "org.bluez.LEAdvertisingManager1"
LE_ADVERTISEMENT = "org.bluez.LEAdvertisement1"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"

SVC_UUID = "a0630100-01c4-4d1e-9b2f-0011778899aa"
CHAR_CONFIGURE = "a0630101-01c4-4d1e-9b2f-0011778899aa"
CHAR_STATUS = "a0630102-01c4-4d1e-9b2f-0011778899aa"
CHAR_SCAN = "a0630103-01c4-4d1e-9b2f-0011778899aa"
CHAR_DEVICE_ID = "a0630104-01c4-4d1e-9b2f-0011778899aa"
CHAR_NODE_INFO = "a0630105-01c4-4d1e-9b2f-0011778899aa"

STATE_DIR = Path(os.environ.get(
    "THOTH_BRAINLINK_DIR",
    str(Path.home() / ".local/state/thothcraft")))
STATE_FILE = STATE_DIR / "brainlink.json"
API_PORT = int(os.environ.get("THOTH_EDGE_PORT") or 18000)


def _lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def wearable_kind(name: Optional[str]) -> Optional[str]:
    """Auto-enrollable wearable kinds from the advertised name — the same
    mapping the apps use (room nodes, brains, ESP/CSI boards are not
    wearables and never get a central session)."""
    n = (name or "").lower()
    if "watch" in n or "infinitime" in n or "pinetime" in n:
        return "watch"
    if "buds" in n or "earbud" in n or "gadpod" in n:
        return "earbuds"
    if "necklace" in n or "pendant" in n or n in ("thoth", "omi", "thothnecklace"):
        return "necklace"
    return None


# Watch GATT (InfiniTime + thoth fork) — payload formats mirror
# firmware/room-node/thoth/bluetooth/pinetime.py.
WATCH_MOTION = "00030002-78fc-48fe-8e23-433b3a1942d0"
WATCH_MOTION_STAMPED = "00030003-78fc-48fe-8e23-433b3a1942d0"
WATCH_SCAN_RESULT = "00040001-78fc-48fe-8e23-433b3a1942d0"
_G_SCALE = 1024.0
IMU_WINDOW_S = 2.0
IMU_MAX_SAMPLES = 32


class ObsEmitter:
    """Batches timeline observations → POST /v1/local/timeline/observations
    on the edge brain. Thread-safe append; one flusher task."""

    def __init__(self) -> None:
        self.api = os.environ.get("THOTH_BRAIN_API", "http://127.0.0.1:18000").rstrip("/")
        self.key = os.environ.get("THOTH_TIMELINE_INGEST_KEY", "")
        self._queue: List[Dict[str, Any]] = []
        self._lock = threading.Lock()

    def emit(self, device: str, kind: str, label: str,
             detail: Optional[str] = None) -> None:
        if not device or not self.key:
            return
        import datetime as _dt
        obs = {
            "id": hashlib.sha256(
                f"{device}{kind}{time.time()}{label}".encode()
            ).hexdigest()[:24],
            "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "kind": kind,
            "device": device,
            "label": label[:500],
            "source_id": "brainlink:hci0",
        }
        if detail:
            obs["detail"] = detail[:2000]
        with self._lock:
            self._queue.append(obs)

    async def run(self) -> None:
        import urllib.request
        while True:
            await asyncio.sleep(10)
            with self._lock:
                batch, self._queue = self._queue[:500], self._queue[500:]
            if not batch:
                continue
            try:
                req = urllib.request.Request(
                    f"{self.api}/v1/local/timeline/observations",
                    data=json.dumps({"observations": batch}).encode(),
                    headers={"X-Timeline-Key": self.key,
                             "Content-Type": "application/json"})
                await asyncio.to_thread(urllib.request.urlopen, req, timeout=10)
            except Exception as exc:
                log.debug("observation POST failed: %s", exc)
                with self._lock:  # requeue — drop oldest beyond bound
                    self._queue = batch + self._queue[:1000]

    async def claims(self) -> Dict[str, Any]:
        """Fresh wearable claims from the brain — a phone claim means yield
        the link. Empty on fetch failure (fail-open: keep the link)."""
        if not self.key:
            return {}
        import urllib.request
        try:
            req = urllib.request.Request(
                f"{self.api}/v1/wearables/claims",
                headers={"X-Timeline-Key": self.key})
            resp = await asyncio.to_thread(
                urllib.request.urlopen, req, timeout=10)
            return json.loads(resp.read()).get("claims") or {}
        except Exception as exc:
            log.debug("claims fetch failed: %s", exc)
            return {}


class ImuWindowBuffer:
    def __init__(self) -> None:
        self.xs: List[float] = []
        self.ys: List[float] = []
        self.zs: List[float] = []
        self.first_ts: Optional[float] = None
        self.last_ts: Optional[float] = None
        self.dropped = 0

    def add(self, x: float, y: float, z: float, ts: float) -> None:
        if self.first_ts is None:
            self.first_ts = ts
        self.xs.append(x)
        self.ys.append(y)
        self.zs.append(z)
        self.last_ts = ts

    def ready(self, now: float) -> bool:
        return self.first_ts is not None and now - self.first_ts >= IMU_WINDOW_S

    def flush(self) -> Optional[Dict[str, Any]]:
        n = len(self.xs)
        if n == 0 or self.first_ts is None or self.last_ts is None:
            return None
        span = max(self.last_ts - self.first_ts, 1e-3)
        value: Dict[str, Any] = {
            "rate_hz": round(n / span, 1), "samples": n,
            "axes": {"x": self.xs[:IMU_MAX_SAMPLES],
                     "y": self.ys[:IMU_MAX_SAMPLES],
                     "z": self.zs[:IMU_MAX_SAMPLES]}}
        if self.dropped:
            value["dropped"] = self.dropped
        self.__init__()
        return value


def _parse_motion_stamped(data: bytes):
    if len(data) < 11:
        return None
    x, y, z, tick_ms, seq = struct.unpack_from("<hhhIB", data, 0)
    return x / _G_SCALE, y / _G_SCALE, z / _G_SCALE, tick_ms, seq


def _parse_motion(data: bytes):
    if len(data) < 6:
        return None
    x, y, z = struct.unpack_from("<hhh", data, 0)
    return x / _G_SCALE, y / _G_SCALE, z / _G_SCALE


def _parse_scan_results(data: bytes):
    if len(data) < 2:
        return []
    n, stride, out = data[1], 16, []
    for i in range(n):
        off = 2 + i * stride
        if off + stride > len(data):
            break
        mac = ":".join(f"{b:02X}" for b in data[off:off + 6])
        (rssi,) = struct.unpack_from("<b", data, off + 6)
        name_len = data[off + 7]
        name = (data[off + 8:off + 8 + name_len].decode("utf-8", "replace")
                if name_len else None)
        out.append((mac, rssi, name))
    return out


class WearableSession:
    """One wearable held as BLE central with reconnect-on-drop — the same
    contract room1's enrolled links honor, so the wrist works without a
    room node. Watch links stream IMU + neighbor-scan; other wearables
    are presence-only."""

    def __init__(self, addr: str, name: str, kind: str,
                 emitter: ObsEmitter, claimed: Callable[[], bool]) -> None:
        self.addr, self.name, self.kind = addr, name, kind
        self._emit = emitter
        self._claimed = claimed
        self._task: Optional[asyncio.Task] = None
        self.connected = False
        self._buf = ImuWindowBuffer()
        self._stamped_seen = False
        self._last_seq: Optional[int] = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._run())

    def _presence(self, up: bool) -> None:
        self._emit.emit(
            self.name, "ble.presence",
            ("link up via brainlink" if up else "link down") +
            f" ({self.kind})", None)

    def _on_motion_stamped(self, _h, data: bytearray) -> None:
        p = _parse_motion_stamped(bytes(data))
        if p is None:
            return
        x, y, z, _tick, seq = p
        if self._last_seq is not None:
            gap = (seq - self._last_seq - 1) & 0xFF
            self._buf.dropped += gap
        self._last_seq = seq
        self._stamped_seen = True
        self._feed(x, y, z)

    def _on_motion(self, _h, data: bytearray) -> None:
        if self._stamped_seen:  # stamped stream covers it — drop dupes
            return
        p = _parse_motion(bytes(data))
        if p is not None:
            self._feed(*p)

    def _feed(self, x: float, y: float, z: float) -> None:
        now = time.time()
        self._buf.add(x, y, z, now)
        if self._buf.ready(now):
            w = self._buf.flush()
            if w:
                self._emit.emit(self.name, "imu.window",
                                f"motion {w['rate_hz']}Hz "
                                f"n={w['samples']}",
                                json.dumps(w))

    def _on_scan(self, _h, data: bytearray) -> None:
        for mac, rssi, name in _parse_scan_results(bytes(data)):
            self._emit.emit(self.name, "ble.rssi",
                            f"saw {name or mac} {rssi}dBm",
                            json.dumps({"mac": mac, "rssi": rssi,
                                        "name": name}))

    async def _subscribe(self, client: Any) -> None:
        uuids = {c.uuid.lower() for s in client.services
                 for c in s.characteristics}
        if WATCH_MOTION_STAMPED in uuids:
            try:
                await client.start_notify(
                    WATCH_MOTION_STAMPED, self._on_motion_stamped)
            except Exception as exc:
                log.debug("stamped motion subscribe: %s", exc)
        if WATCH_MOTION in uuids:
            try:
                await client.start_notify(WATCH_MOTION, self._on_motion)
            except Exception as exc:
                log.debug("raw motion subscribe: %s", exc)
        if WATCH_SCAN_RESULT in uuids:
            try:
                await client.start_notify(WATCH_SCAN_RESULT, self._on_scan)
            except Exception as exc:
                log.debug("scan-result subscribe: %s", exc)

    async def _run(self) -> None:
        backoff = 5.0
        while True:
            if self._claimed():
                # Phone wants the link — yield; it wins the next advert.
                await asyncio.sleep(5)
                continue
            try:
                from bleak import BleakClient
                # Direct-by-address: the observer's own discovery keeps the
                # device hot in BlueZ's cache, and the controller waits out
                # sparse advert windows during the connect timeout — a
                # fresh find_device_by_address scan would miss them.
                async with BleakClient(self.addr, timeout=30.0) as client:
                    self.connected = True
                    backoff = 5.0
                    self._presence(True)
                    log.info("wearable link up: %s (%s)",
                             self.name, self.addr)
                    if self.kind == "watch":
                        await self._subscribe(client)
                    while client.is_connected:
                        if self._claimed():
                            log.info("wearable %s: yielding link to phone claim",
                                     self.name)
                            await client.disconnect()
                            break
                        await asyncio.sleep(2)
                    self.connected = False
                    self._presence(False)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                if self.connected:
                    self._presence(False)
                self.connected = False
                log.debug("wearable %s: %s", self.name, exc)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)


def _device_id() -> str:
    """The brain's stable id — uplink's cloud device_id when present."""
    env = os.environ.get("THOTH_DEVICE_ID")
    if env:
        return env
    for cand in (
        Path("/var/lib/docker/volumes/thothcraft-local_data/_data/uplink-state.json"),
        Path.home() / ".local/state/thothcraft/uplink-state.json",
        Path("/data/uplink-state.json"),
    ):
        try:
            st = json.loads(cand.read_text())
            if st.get("device_id"):
                return str(st["device_id"])
        except Exception:
            continue
    try:
        return Path("/etc/machine-id").read_text().strip()[:12]
    except Exception:
        return "thoth-brain"


DEVICE_ID = _device_id()
ADV_NAME = os.environ.get(
    "THOTH_BRAINLINK_NAME", f"thothcraft-brain-{DEVICE_ID[-6:]}")


def _load_state() -> Dict[str, Any]:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


class Brainlink:
    """State machine + file persistence. Thread-safe enough for the
    single dbus writer + reader loop."""

    # BLE names the observer matches — room nodes advertise
    # ``thothcraft-room1-<id6>``, unprovisioned nodes ``thoth-setup-*``,
    # wearables ``thothcraft-watch-*`` etc. The a0630100 service uuid in
    # an advert marks a commissioning-capable node.
    SEEN_PREFIXES = ("thothcraft-", "thoth-setup-", "thoth-")
    SEEN_SERVICE = SVC_UUID

    def __init__(self) -> None:
        saved = _load_state()
        sense = saved.get("sense") if isinstance(saved.get("sense"), dict) else None
        state = (saved.get("state") or {}).get("state") if isinstance(
            saved.get("state"), dict) else None
        self.sense: Optional[Dict[str, Any]] = sense
        # A remembered partner goes straight to online — the link was
        # already established; failing that, we wait for a write.
        self.state: str = "online" if state == "online" and sense else "unprovisioned"
        self.fail_reason: Optional[str] = None
        # Observer role: thoth devices seen advertising nearby. addr ->
        # {name, rssi, last_seen} — surfaced via compute-link as "seen".
        self.seen: Dict[str, Dict[str, Any]] = {}

    def status(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"state": self.state, "ip": _lan_ip()}
        if self.fail_reason:
            out["reason"] = self.fail_reason
        return out

    def node_info(self) -> Dict[str, Any]:
        return {"ip": _lan_ip(), "port": API_PORT, "device_id": DEVICE_ID}

    def note_seen(self, addr: str, name: Optional[str], rssi: Any) -> None:
        if not addr:
            return
        rec = self.seen.setdefault(addr, {})
        if name:
            rec["name"] = name
        if isinstance(rssi, int):
            rec["rssi"] = rssi
        rec["last_seen"] = time.time()

    def seen_list(self) -> List[Dict[str, Any]]:
        out = []
        for addr, rec in self.seen.items():
            row = {"addr": addr, **rec}
            row["age_s"] = int(time.time() - rec.get("last_seen", 0))
            out.append(row)
        return sorted(out, key=lambda r: r["age_s"])

    def persist(self) -> None:
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps({
                "state": {"state": self.state, "ip": _lan_ip()},
                "sense": self.sense,
                "seen": self.seen_list(),
                "updated_at": time.time(),
            }))
        except Exception as exc:
            log.debug("persist failed: %s", exc)

    def configure(self, payload: Dict[str, Any]) -> None:
        """Room node pushed {ssid,psk,node:{...}}."""
        if payload.get("forget"):
            self.sense = None
            self.state = "unprovisioned"
            self.persist()
            return
        node = payload.get("node") if isinstance(payload.get("node"), dict) else None
        if node:
            self.sense = {
                "device_id": str(node.get("device_id") or "") or None,
                "name": str(node.get("name") or "") or None,
                "ip": str(node.get("ip") or "") or None,
                "port": int(node.get("port") or 0) or None,
            }
        self.state = "provisioning"
        self.fail_reason = None
        self.persist()

        ssid = str(payload.get("ssid") or "")
        psk = str(payload.get("psk") or "")
        if os.environ.get("THOTH_BRAINLINK_APPLY_WIFI") == "1" and ssid:
            try:
                cp = subprocess.run(
                    ["nmcli", "dev", "wifi", "connect", ssid,
                     *(["password", psk] if psk else [])],
                    capture_output=True, text=True, timeout=40)
                if cp.returncode != 0:
                    self.state = "failed"
                    self.fail_reason = (cp.stderr or cp.stdout or "nmcli failed").strip()[:120]
                    self.persist()
                    return
            except Exception as exc:
                self.state = "failed"
                self.fail_reason = str(exc)[:120]
                self.persist()
                return
        elif _lan_ip() == "127.0.0.1":
            # Sense partner recorded, but this box has no LAN and creds
            # weren't applied — stay unprovisioned until a real creds
            # write or Wi-Fi joins. Room nodes re-push on this state.
            self.state = "unprovisioned"
            self.persist()
            return
        # Already-on-LAN boxes (docker host, wired): creds are recorded
        # for the sense partner; we're online immediately — including
        # creds-less {node:…} discovery writes.
        self.state = "online"
        self.persist()
        log.info("linked sense node %s (%s) — state=online",
                 (self.sense or {}).get("name"), (self.sense or {}).get("ip"))


class GattApp:
    """BlueZ peripheral: a0630100 commissioning service."""

    def __init__(self, link: Brainlink) -> None:
        self.link = link
        self.emitter = ObsEmitter()
        # addr → WearableSession for auto-enrolled wearables (watch,
        # necklace, earbuds): room1-independent central hosting.
        self.wearables: Dict[str, WearableSession] = {}
        self._adv_emit: Dict[str, float] = {}  # addr → last advert-relay ts
        self._claims: set = set()  # device keys with a fresh phone claim
        self._bus = None
        self._status_char = None
        self._adv_path = "/org/thoth/brainlink/adv"

    def _build(self):
        from dbus_next import Variant
        from dbus_next.service import (PropertyAccess, ServiceInterface,
                                       dbus_property, method, signal)
        read_only = {"access": PropertyAccess.READ}
        app = self

        class ObjMgr(ServiceInterface):
            def __init__(self):
                super().__init__(OBJECT_MANAGER)

            @method()
            def GetManagedObjects(self) -> "a{oa{sa{sv}}}":
                return app._managed_objects()

        class Svc(ServiceInterface):
            def __init__(self, path, uuid, primary=True):
                super().__init__(GATT_SERVICE)
                self.path, self.uuid, self.primary = path, uuid, primary

            @dbus_property(**read_only)
            def UUID(self) -> "s":
                return self.uuid

            @dbus_property(**read_only)
            def Primary(self) -> "b":
                return self.primary

            @dbus_property(**read_only)
            def Includes(self) -> "ao":
                return []

        class Char(ServiceInterface):
            def __init__(self, path, uuid, service_path, flags,
                         read_fn=None, write_fn=None):
                super().__init__(GATT_CHAR)
                self.path, self.uuid, self.service_path = path, uuid, service_path
                self._flags, self._read, self._write = flags, read_fn, write_fn
                self._notifying = False

            @dbus_property(**read_only)
            def UUID(self) -> "s":
                return self.uuid

            @dbus_property(**read_only)
            def Service(self) -> "o":
                return self.service_path

            @dbus_property(**read_only)
            def Flags(self) -> "as":
                return self._flags

            @dbus_property(**read_only)
            def NotifyAcquired(self) -> "b":
                return self._notifying

            @method()
            def ReadValue(self, options: "a{sv}") -> "ay":
                return bytes(self._read()) if self._read else b""

            @method()
            def WriteValue(self, value: "ay", options: "a{sv}"):
                if self._write:
                    self._write(bytes(value))

            @method()
            def StartNotify(self):
                self._notifying = True
                app._emit_status()

            @method()
            def StopNotify(self):
                self._notifying = False

            @signal()
            def PropertiesChanged(self, iface: "s", changed: "a{sv}",
                                  invalidated: "as"):
                return [iface, changed, invalidated]

        class Adv(ServiceInterface):
            def __init__(self):
                super().__init__(LE_ADVERTISEMENT)

            @dbus_property(**read_only)
            def Type(self) -> "s":
                return "peripheral"

            @dbus_property(**read_only)
            def ServiceUUIDs(self) -> "as":
                return [SVC_UUID]

            @dbus_property(**read_only)
            def LocalName(self) -> "s":
                return ADV_NAME

            @dbus_property(**read_only)
            def Includes(self) -> "as":
                return ["tx-power"]

            @method()
            def Release(self):
                pass

        self._objmgr_cls, self._svc_cls = ObjMgr, Svc
        self._char_cls, self._adv_cls = Char, Adv

    def _managed_objects(self) -> Dict[str, Any]:
        from dbus_next import Variant
        svc = "/org/thoth/brainlink/svc0"
        chars = {
            f"{svc}/char0": (CHAR_CONFIGURE, ["write"]),
            f"{svc}/char1": (CHAR_STATUS, ["read", "notify"]),
            f"{svc}/char2": (CHAR_SCAN, ["read"]),
            f"{svc}/char3": (CHAR_DEVICE_ID, ["read"]),
            f"{svc}/char4": (CHAR_NODE_INFO, ["read"]),
        }
        objs: Dict[str, Any] = {
            svc: {GATT_SERVICE: {
                "UUID": Variant("s", SVC_UUID),
                "Primary": Variant("b", True),
                "Includes": Variant("ao", []),
            }},
            self._adv_path: {LE_ADVERTISEMENT: {
                "Type": Variant("s", "peripheral"),
                # Keep the advert <=31 bytes so BlueZ emits a LEGACY
                # PDU — extended adverts are invisible to legacy-only
                # radios (Pi3 BCM43438), which is how room1 finds us.
                # Service UUID stays out: room1 matches on LocalName.
                "LocalName": Variant("s", ADV_NAME),
                "Includes": Variant("as", ["tx-power"]),
            }},
        }
        for path, (uuid, flags) in chars.items():
            objs[path] = {GATT_CHAR: {
                "UUID": Variant("s", uuid),
                "Service": Variant("o", svc),
                "Flags": Variant("as", flags),
            }}
        return objs

    def _emit_status(self) -> None:
        ch = self._status_char
        if ch is not None and ch._notifying:
            try:
                from dbus_next import Variant
                ch.PropertiesChanged(
                    GATT_CHAR,
                    {"Value": Variant("ay", json.dumps(
                        self.link.status()).encode())}, [])
            except Exception:
                pass

    def _on_configure(self, raw: bytes) -> None:
        try:
            payload = json.loads(raw.decode())
        except Exception:
            payload = {}
        try:
            self.link.configure(payload)
        except Exception as exc:
            log.debug("configure failed: %s", exc)
        self._emit_status()

    def _wifi_scan(self) -> List[Dict[str, Any]]:
        try:
            cp = subprocess.run(
                ["nmcli", "-t", "-f", "SSID,SIGNAL", "dev", "wifi", "list"],
                capture_output=True, text=True, timeout=15)
            out = []
            for line in cp.stdout.splitlines():
                ssid, _, sig = line.partition(":")
                if ssid:
                    out.append({"ssid": ssid, "signal": int(sig or 0)})
            return out[:40]
        except Exception:
            return []

    async def register(self, adapter: str = "hci0") -> None:
        from dbus_next import BusType, Message, Variant
        from dbus_next.aio import MessageBus

        self._build()
        self._bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        root = "/org/thoth/brainlink"
        svc = f"{root}/svc0"
        bus = self._bus
        bus.export(root, self._objmgr_cls())
        bus.export(svc, self._svc_cls(svc, SVC_UUID))

        self._status_char = self._char_cls(
            f"{svc}/char1", CHAR_STATUS, svc, ["read", "notify"],
            read_fn=lambda: json.dumps(self.link.status()).encode())
        bus.export(f"{svc}/char0", self._char_cls(
            f"{svc}/char0", CHAR_CONFIGURE, svc, ["write"],
            write_fn=self._on_configure))
        bus.export(f"{svc}/char1", self._status_char)
        bus.export(f"{svc}/char2", self._char_cls(
            f"{svc}/char2", CHAR_SCAN, svc, ["read"],
            read_fn=lambda: json.dumps(self._wifi_scan()).encode()))
        bus.export(f"{svc}/char3", self._char_cls(
            f"{svc}/char3", CHAR_DEVICE_ID, svc, ["read"],
            read_fn=lambda: DEVICE_ID.encode()))
        bus.export(f"{svc}/char4", self._char_cls(
            f"{svc}/char4", CHAR_NODE_INFO, svc, ["read"],
            read_fn=lambda: json.dumps(self.link.node_info()).encode()))
        bus.export(self._adv_path, self._adv_cls())

        for prop, sig, val in (("Powered", "b", True),
                               ("Discoverable", "b", True),
                               ("DiscoverableTimeout", "u", 0)):
            try:
                await bus.call(Message(
                    destination=BLUEZ, path=f"/org/bluez/{adapter}",
                    interface="org.freedesktop.DBus.Properties",
                    member="Set", signature="ssv",
                    body=["org.bluez.Adapter1", prop, Variant(sig, val)]))
            except Exception as exc:
                log.debug("adapter set %s failed: %s", prop, exc)
        reply = await bus.call(Message(
            destination=BLUEZ, path=f"/org/bluez/{adapter}",
            interface=GATT_MANAGER, member="RegisterApplication",
            signature="oa{sv}", body=[root, {}]))
        if reply.message_type.name == "ERROR":
            raise RuntimeError(f"GattManager1: {reply.body}")
        reply = await bus.call(Message(
            destination=BLUEZ, path=f"/org/bluez/{adapter}",
            interface=LE_ADV_MANAGER, member="RegisterAdvertisement",
            signature="oa{sv}", body=[self._adv_path, {}]))
        if reply.message_type.name == "ERROR":
            raise RuntimeError(f"LEAdvertisingManager1: {reply.body}")
        log.info("brainlink advertising as %s (device %s)", ADV_NAME, DEVICE_ID)
        await self._start_observer(adapter)

    # -- observer role -----------------------------------------------------------
    # Watch-modeled discovery: BlueZ StartDiscovery keeps the device list
    # hot; we poll GetManagedObjects (catches devices seen before this
    # daemon started too — no reliance on InterfacesAdded timing) and
    # record thoth-named / a0630100-carrying devices so a room node is
    # "discovered" the moment it's on-air.
    async def _start_observer(self, adapter: str) -> None:
        from dbus_next import Message, Variant

        bus = self._bus
        try:
            await bus.call(Message(
                destination=BLUEZ, path=f"/org/bluez/{adapter}",
                interface="org.bluez.Adapter1", member="SetDiscoveryFilter",
                signature="a{sv}",
                body=[{"Transport": Variant("s", "le"),
                       "DuplicateData": Variant("b", True)}]))
        except Exception as exc:
            log.debug("SetDiscoveryFilter failed: %s", exc)
        try:
            reply = await bus.call(Message(
                destination=BLUEZ, path=f"/org/bluez/{adapter}",
                interface="org.bluez.Adapter1", member="StartDiscovery"))
            if reply and reply.message_type.name == "ERROR":
                log.info("StartDiscovery failed: %s", reply.body)
            else:
                log.info("observer: scanning for thoth devices")
        except Exception as exc:
            log.info("StartDiscovery failed: %s", exc)
        asyncio.create_task(self._observer_poll(adapter))

    async def _observer_poll(self, adapter: str) -> None:
        from dbus_next import Message

        def _v(x):
            return x.value if hasattr(x, "value") else x

        while True:
            # Refresh phone claims first — a fresh claim means the phone
            # owns the link; we yield while it lasts (~90s TTL).
            self._claims = set(await self.emitter.claims())
            try:
                reply = await self._bus.call(Message(
                    destination=BLUEZ, path="/",
                    interface="org.freedesktop.DBus.ObjectManager",
                    member="GetManagedObjects"))
                objs = reply.body[0] if reply.body else {}
                for path, ifaces in objs.items():
                    dev = ifaces.get("org.bluez.Device1")
                    if not dev:
                        continue
                    if f"/org/bluez/{adapter}/" not in path:
                        continue
                    name = _v(dev.get("Name"))
                    addr = _v(dev.get("Address"))
                    rssi = _v(dev.get("RSSI"))
                    uuids = [str(_v(u)).lower() for u in
                             (dev.get("ServiceUUIDs") or [])]
                    low = (name or "").lower()
                    hit = (any(low.startswith(p) for p in
                               ("thothcraft-", "thoth-setup-", "thoth-"))
                           or SVC_UUID in uuids)
                    if hit and addr:
                        first = addr not in self.link.seen
                        self.link.note_seen(addr, name, rssi)
                        if first:
                            log.info("thoth device discovered: %s (%s)",
                                     name, addr)
                        kind = wearable_kind(name)
                        if kind == "watch" and addr not in self.wearables:
                            # Central link only for stream sources — a held
                            # link on a single-connection wearable would
                            # block the phone app from reaching it.
                            key = addr.upper()
                            sess = WearableSession(
                                addr, name or addr, kind, self.emitter,
                                claimed=lambda k=key: (
                                    k in self._claims or "*" in self._claims))
                            self.wearables[addr] = sess
                            sess.start()
                            log.info("auto-enrolling %s as %s (%s)",
                                     name, kind, addr)
                        elif kind:
                            # Advert-relayed presence for link-free kinds —
                            # throttled so a chatty advert doesn't flood
                            # the timeline.
                            last = self._adv_emit.get(addr, 0)
                            if time.time() - last > 60:
                                self._adv_emit[addr] = time.time()
                                self.emitter.emit(
                                    name or addr, "ble.rssi",
                                    f"{kind} nearby {rssi}dBm", None)
            except Exception as exc:
                log.debug("observer poll failed: %s", exc)
            self.link.persist()  # refresh seen ages/state every pass
            await asyncio.sleep(15)


async def main() -> None:
    link = Brainlink()
    link.persist()
    app = GattApp(link)
    while True:
        try:
            await app.register()
            break
        except Exception as exc:
            log.warning("register failed (%s) — retrying in 5s", exc)
            await asyncio.sleep(5)
    log.info("state=%s — waiting for room-node commissioning writes",
             link.state)
    asyncio.create_task(app.emitter.run())
    while True:  # keep the dbus connection alive; periodic status pings
        await asyncio.sleep(30)
        app._emit_status()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
