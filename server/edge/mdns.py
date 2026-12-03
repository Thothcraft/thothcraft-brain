"""Edge LAN discovery: advertise ``_thoth-edge._tcp`` via zeroconf.

Runs only when the profile mounts edge services and ``EDGE_MDNS=1``.
Inside a bridge-networked container the advertised address is the
container IP — end-to-end discovery needs host networking or an avahi
reflector on the box (deploy/edge/README §discovery); direct hostname/IP
configuration remains the fallback.
"""

from __future__ import annotations

import logging
import os
import socket

log = logging.getLogger(__name__)

SERVICE_TYPE = "_thoth-edge._tcp.local."
SERVICE_PORT = 8080


class MdnsAdvertiser:
    def __init__(self, hostname: str | None = None, port: int = SERVICE_PORT):
        self.hostname = hostname or os.getenv("EDGE_HOSTNAME") or socket.gethostname()
        self.port = port
        self._zc = None
        self._info = None

    def start(self) -> bool:
        if os.getenv("EDGE_MDNS", "0") not in ("1", "true", "yes"):
            return False
        try:
            from zeroconf import ServiceInfo, Zeroconf
        except ImportError:
            log.warning("mdns: zeroconf not installed — LAN advertisement off")
            return False
        addresses = [socket.inet_aton(socket.gethostbyname(socket.gethostname()))]
        name = f"thoth-edge.{SERVICE_TYPE}"
        self._info = ServiceInfo(
            SERVICE_TYPE, name, addresses=addresses, port=self.port,
            properties={"profile": "edge", "v": "1"},
            server=f"{self.hostname}.local.")
        self._zc = Zeroconf()
        self._zc.register_service(self._info)
        log.info("mdns: advertising %s on %s.local:%d",
                 SERVICE_TYPE, self.hostname, self.port)
        return True

    def stop(self) -> None:
        if self._zc is not None:
            try:
                self._zc.unregister_service(self._info)
                self._zc.close()
            except Exception:
                pass


def start() -> "MdnsAdvertiser | None":
    adv = MdnsAdvertiser()
    return adv if adv.start() else None
