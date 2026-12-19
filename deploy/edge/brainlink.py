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

Run:  uv run --with dbus-next deploy/edge/brainlink.py
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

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
                "ServiceUUIDs": Variant("as", [SVC_UUID]),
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
    while True:  # keep the dbus connection alive; periodic status pings
        await asyncio.sleep(30)
        app._emit_status()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
