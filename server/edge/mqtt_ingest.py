"""BR-F6: subscribe ``thoth/+/+`` on ``MQTT_URL``; envelope → context evidence.

Envelope contract is the frozen ``mqtt-envelope`` schema
(``{"v":1,"ts","node_id","subject","data"}``); ``node_id`` must be a
registered node — unregistered publishers are dropped, never provisioned
implicitly. ``external_id = node:subject:ts`` makes broker redelivery and
outage backfill idempotent; malformed payloads are logged and dropped, a
bad message can never take the ingest loop down.

Started on app startup by ``server.startup`` when the profile mounts edge
services and ``MQTT_URL`` is set; ``paho-mqtt`` is imported lazily so the
package stays optional for dev installs.
"""

from __future__ import annotations

import json
import logging
import os
import re
from urllib.parse import urlparse

from sqlalchemy.orm import sessionmaker

log = logging.getLogger(__name__)

_MAX_PAYLOAD_BYTES = 1024 * 1024
_SUBJECT_RE = re.compile(r"^[a-z0-9_.]+\.v[0-9]+$")
_TOPIC_RE = re.compile(r"^thoth/[^/]+/[^/]+$")


def valid_envelope(env: object) -> bool:
    """Minimal structural check of the frozen mqtt-envelope schema."""
    return (isinstance(env, dict)
            and env.get("v") == 1
            and isinstance(env.get("ts"), (int, float))
            and isinstance(env.get("node_id"), str)
            and bool(re.match(r"^[a-zA-Z0-9_-]+$", env["node_id"]))
            and isinstance(env.get("subject"), str)
            and bool(_SUBJECT_RE.match(env["subject"]))
            and isinstance(env.get("data"), dict))


def handle_envelope(payload: bytes, session_factory: sessionmaker) -> bool:
    """One MQTT payload → evidence row for the node's owner.

    Returns True when the payload parsed and validated (stored or dropped
    as a duplicate); False for malformed input or unknown nodes. Never
    raises — the broker redelivers, the broker is not trusted.
    """
    if len(payload) > _MAX_PAYLOAD_BYTES:
        log.warning("mqtt ingest: oversize payload dropped (%d bytes)", len(payload))
        return False
    try:
        env = json.loads(payload)
    except Exception:
        log.info("mqtt ingest: non-JSON payload dropped")
        return False
    if not valid_envelope(env):
        log.info("mqtt ingest: invalid envelope dropped")
        return False

    from server.db import EdgeNode
    from server.v1.context import apply_evidence_items

    node_id = env["node_id"]
    subject = env["subject"]
    data = env["data"]
    with session_factory() as db:
        node = db.query(EdgeNode).filter(EdgeNode.node_id == node_id).first()
        if node is None:
            log.info("mqtt ingest: unregistered node %s dropped", node_id)
            return False
        confidence = data.get("confidence")
        item = {
            "key": subject,
            "value": data,
            "timestamp": float(env["ts"]),
            "external_id": f"{node_id}:{subject}:{env['ts']}",
            "source_id": node_id,
            "device_id": node_id,
            "confidence": (float(confidence)
                           if isinstance(confidence, (int, float))
                           and 0.0 <= confidence <= 1.0 else None),
            "provenance": {"transport": "mqtt", "v": env["v"]},
        }
        rows = apply_evidence_items(db, node.user_id, [item])
        return bool(rows)


class MqttIngest:
    """Thin wrapper owning the paho client lifecycle."""

    def __init__(self, session_factory: sessionmaker):
        self._session_factory = session_factory
        self._client = None

    def start(self) -> bool:
        url = os.getenv("MQTT_URL")
        if not url:
            return False
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            log.warning("mqtt ingest: paho-mqtt not installed — ingest disabled")
            return False
        parsed = urlparse(url if "://" in url else f"mqtt://{url}")
        self._client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"thoth-edge-{os.uname().nodename}")
        if parsed.username:
            self._client.username_pw_set(parsed.username, parsed.password or "")
        if parsed.scheme in ("mqtts", "ssl"):
            self._client.tls_set()

        def _on_message(_c, _u, msg):
            try:
                if _TOPIC_RE.match(msg.topic or ""):
                    handle_envelope(msg.payload, self._session_factory)
            except Exception:
                log.exception("mqtt ingest: handler error")

        self._client.on_message = _on_message
        self._client.connect(parsed.hostname, parsed.port or 1883, keepalive=30)
        self._client.subscribe("thoth/+/+", qos=1)
        self._client.loop_start()
        log.info("mqtt ingest: subscribed thoth/+/+ on %s:%s",
                 parsed.hostname, parsed.port or 1883)
        return True

    def stop(self) -> None:
        if self._client is not None:
            try:
                self._client.loop_stop()
                self._client.disconnect()
            except Exception:
                pass


def start(session_factory: sessionmaker) -> "MqttIngest | None":
    ingest = MqttIngest(session_factory)
    return ingest if ingest.start() else None
