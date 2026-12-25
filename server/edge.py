"""Local Brain entrypoint for persistent desktop, phone, and fleet APIs."""

import asyncio
import hmac
import logging
import ipaddress
import threading
import subprocess
import tempfile
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import Column, DateTime, String, text
from sqlalchemy.orm import Session

from server.remote_desktop import router as remote_desktop_router
from server.thoth.gateway import router as thoth_router
from server.thoth.runtime import serve
from server.auth import create_access_token, get_current_user
from server.db import Base, SessionLocal, User, engine, get_db
from server.desktop_media import router as desktop_media
from server.desktop_chat import router as desktop_chat
from server.endpoints.device_endpoints import router as devices
from server.endpoints.file_endpoints import router as files
from server.init_db import initialize_database
from server.local_media import read_screen_text, synthesize, transcribe_segments
from server.v1 import router as v1
from server.v1.app_compat import _local_owner, _now, _put, root_router
from server.v1.edge_timeline import collect_forever, report_forever, router as timeline_router

logger = logging.getLogger(__name__)


def owner(db: Session) -> User:
    account_id = os.getenv("THOTH_LOCAL_OWNER_ID")
    account = db.get(User, int(account_id)) if account_id and account_id.isdecimal() else None
    if account is None:
        firebase_uid = os.getenv("THOTH_LOCAL_OWNER_FIREBASE_UID")
        if firebase_uid:
            account = db.query(User).filter(User.firebase_uid == firebase_uid).first()
    if account is None:
        raise HTTPException(503, "Local owner is not enrolled")
    return account


@asynccontextmanager
async def lifespan(_app):
    if os.getenv("BRAIN_PROFILE") != "edge":
        raise RuntimeError("The local Brain requires BRAIN_PROFILE=edge")
    firebase_uid = os.getenv("THOTH_LOCAL_OWNER_FIREBASE_UID")
    if firebase_uid and not os.getenv("FIREBASE_PROJECT_ID", "").strip():
        raise RuntimeError("Set FIREBASE_PROJECT_ID for the configured Firebase owner")
    key = os.getenv("THOTH_EDGE_ACCESS_KEY", "")
    if key and len(key) < 32:
        raise RuntimeError("THOTH_EDGE_ACCESS_KEY must contain at least 32 characters")
    # Edge rows still reference local identity, fleet and audit tables.
    Base.metadata.create_all(engine)
    if not initialize_database():
        raise RuntimeError("Local Brain database initialization failed")
    if not firebase_uid and key:
        with SessionLocal() as db:
            if not os.getenv("THOTH_LOCAL_OWNER_ID"):
                local = db.query(User).filter_by(username="local-owner").first()
                if local is None:
                    local = User(username="local-owner", role=0, plan="free")
                    db.add(local)
                    db.commit()
                os.environ["THOTH_LOCAL_OWNER_ID"] = str(local.userId)
            owner(db)
    workers = [asyncio.create_task(worker()) for worker in (collect_forever, report_forever)]
    workers.append(asyncio.create_task(serve(_app, owner), name="thoth-runtime"))
    try:
        yield
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


app = FastAPI(title="Thothcraft Local Brain", lifespan=lifespan)
desktop_origins = [origin.strip() for origin in os.getenv("THOTH_DESKTOP_ORIGINS", "").split(",") if origin.strip()]
if desktop_origins:
    if "*" in desktop_origins:
        raise RuntimeError("Configure exact desktop browser origins")
    # Packaged desktop apps serve the renderer from an ephemeral loopback
    # port, so trusted local origins also come through the loopback regex.
    app.add_middleware(
        CORSMiddleware, allow_origins=desktop_origins,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["*"],
    )
app.include_router(v1, prefix="/v1")
app.include_router(root_router)
app.include_router(timeline_router)
app.include_router(thoth_router)
app.include_router(desktop_media)
app.include_router(desktop_chat)
app.include_router(devices, prefix="/api")
app.include_router(files, prefix="/api")


@app.api_route("/v1/health", methods=["GET", "HEAD"])
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok", "profile": "edge"}


class SessionRequest(BaseModel):
    secret: str = Field(max_length=256)


@app.post("/v1/edge/session")
def session(request: SessionRequest, response: Response, db: Session = Depends(get_db)):
    expected = os.getenv("THOTH_EDGE_ACCESS_KEY")
    if not expected:
        raise HTTPException(404, "Local key sign-in is disabled")
    if not hmac.compare_digest(expected.encode(), request.secret.encode()):
        raise HTTPException(401, "Invalid local access key")
    account = owner(db)
    response.headers["Cache-Control"] = "no-store"
    token = create_access_token({"sub": str(account.userId)}, expires_delta=timedelta(hours=12))
    return {"access_token": token, "token_type": "bearer"}


def local_owner(user: User = Depends(get_current_user)) -> User:
    if not _local_owner(user):
        raise HTTPException(404, "Local capture is unavailable for this account")
    return user


app.include_router(remote_desktop_router, dependencies=[Depends(local_owner)])


@app.get("/v1/edge/account")
def edge_account(user: User = Depends(local_owner)):
    return {"username": user.username, "email": user.email}


@app.get("/v1/edge/pairing-code")
def pairing_code(response: Response):
    """Compatibility discovery endpoint. Proof of possession stays on the host."""
    response.headers["Cache-Control"] = "no-store"
    try:
        paired = Path("/data/pairing-code.txt").read_text().startswith("paired ")
    except OSError:
        paired = False
    return {"paired": paired}


@app.get("/v1/local/compute-link")
def compute_link(user: User = Depends(local_owner)):
    """Sense+compute link state written by the thoth-brainlink daemon:
    this headless box's BLE commissioning state and the room1 sense
    node that owns it. No daemon yet -> unprovisioned."""
    import json as _json
    doc = None
    for path in (Path("/var/lib/thothcraft/brainlink.json"),
                 Path.home() / ".local" / "state" / "thothcraft" / "brainlink.json"):
        try:
            doc = _json.loads(path.read_text())
            break
        except OSError:
            continue
    if doc is None:
        doc = {"state": {"state": "unprovisioned"}, "sense": {}}
    sense = doc.get("sense") or {}
    seen = doc.get("seen") if isinstance(doc.get("seen"), list) else []
    return {
        "state": (doc.get("state") or {}).get("state", "unprovisioned"),
        "ip": (doc.get("state") or {}).get("ip"),
        "sense": {
            "device_id": sense.get("device_id"),
            "name": sense.get("name"),
            "ip": sense.get("ip"),
            "port": sense.get("port"),
            "linked": bool(sense),
        },
        # thoth devices discovered advertising nearby (observer role) —
        # a room node appears here the instant it's on-air, before the
        # commissioning link forms.
        "seen": seen[:20],
    }


class WearableClaimRow(Base):
    """Single-connection wearables (the watch) can be held by exactly one
    central. The phone asserts a short-lived claim while it wants the link;
    brainlink yields while any fresh phone claim exists and reclaims when it
    expires — phone when present, brain when away."""
    __tablename__ = "edge_wearable_claim"
    device = Column(String(255), primary_key=True)  # BLE MAC, uppercased, or "*"
    holder = Column(String(64), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)


class WearableClaimRequest(BaseModel):
    device: str = Field(min_length=1, max_length=255)
    holder: str = Field(default="phone", max_length=64)
    ttl_s: int = Field(default=90, ge=0, le=300)


_CLAIM_MAX_TTL = 300


@app.post("/v1/wearables/claim")
def wearable_claim(request: WearableClaimRequest, user: User = Depends(local_owner),
                   db: Session = Depends(get_db)):
    device = request.device.upper()
    if request.ttl_s <= 0:
        db.query(WearableClaimRow).filter(WearableClaimRow.device == device).delete()
        db.commit()
        return {"claimed": False}
    row = db.get(WearableClaimRow, device) or WearableClaimRow(device=device)
    row.holder = request.holder[:64]
    row.expires_at = datetime.now(timezone.utc) + timedelta(seconds=min(request.ttl_s, _CLAIM_MAX_TTL))
    db.merge(row)
    db.commit()
    return {"claimed": True, "until": row.expires_at.isoformat()}


@app.get("/v1/wearables/claims")
async def wearable_claims(request: Request, db: Session = Depends(get_db)):
    """Active claims. The collector credential (brainlink) or the owner's
    bearer token — same credential split as the timeline ingest."""
    from server.auth import oauth2_scheme

    supplied = request.headers.get("X-Timeline-Key")
    if supplied is not None:
        expected = os.getenv("THOTH_TIMELINE_INGEST_KEY", "")
        if len(expected) < 32 or not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise HTTPException(401, "Invalid timeline collector credential")
    else:
        get_current_user(request, await oauth2_scheme(request), db)
    now = datetime.now(timezone.utc)
    stale = db.query(WearableClaimRow).filter(WearableClaimRow.expires_at <= now).all()
    if stale:
        for row in stale:
            db.delete(row)
        db.commit()
    return {
        "claims": {
            row.device: {"holder": row.holder, "until": row.expires_at.isoformat()}
            for row in db.query(WearableClaimRow).all()
        }
    }


async def bounded_body(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "Capture exceeds the size limit")
        body.extend(chunk)
    if not body:
        raise HTTPException(400, "Capture is empty")
    return bytes(body)


def _capture_dir(user: User, *parts: str) -> Path:
    return Path(os.getenv("THOTH_CAPTURE_DIR", "/data/captures")) / str(user.userId) / Path(*parts)


def _prune_audio(user: User) -> None:
    """Keep raw recordings for THOTH_AUDIO_RETENTION_DAYS (default 7)."""
    try:
        days = int(os.getenv("THOTH_AUDIO_RETENTION_DAYS", "7"))
    except ValueError:
        days = 7
    if days <= 0:
        return
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    for path in _capture_dir(user, "audio").glob("*.wav"):
        try:
            if datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc) < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            continue


@app.post("/v1/edge/transcribe")
async def transcribe(
    request: Request, user: User = Depends(local_owner), db: Session = Depends(get_db)
):
    body = await bounded_body(request, 8 * 1024 * 1024)
    try:
        processed = await asyncio.to_thread(transcribe_segments, body, maximum_seconds=60)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Local transcription failed")
        raise HTTPException(422, "Could not transcribe this capture") from None
    segments = [
        {
            "id": str(uuid.uuid4()), "text": segment.text.strip(), "start": segment.start,
            "end": segment.end, "speaker": "SPEAKER_00", "is_user": False,
            "speech_profile_processed": False,
        }
        for segment in processed
    ]
    content = " ".join(segment["text"] for segment in segments)
    if not content:
        return {"text": "", "conversation_id": None}
    stamp = _now()
    device_name = str(request.query_params.get("device") or "Desktop")[:80]
    conversation = _put(db, user, "conversation", {
        "source": "device_sync", "started_at": stamp, "finished_at": stamp, "status": "completed",
        "transcript_segments": segments, "structured": {
            "title": f"{device_name} recording", "overview": " ".join(segment.get("text", "") for segment in segments)[:400],
            "category": "other", "emoji": "", "action_items": [], "events": [],
        },
    })
    # Retain the raw capture alongside the transcript so clients can play it
    # back later — GET /v1/edge/audio/{conversation_id}.
    directory = _capture_dir(user, "audio")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    (directory / f"{conversation['id']}.wav").write_bytes(body)
    await asyncio.to_thread(_prune_audio, user)
    return {"text": content, "conversation_id": conversation["id"]}


@app.get("/v1/edge/audio/{capture_id}")
def audio_capture(capture_id: str, user: User = Depends(local_owner)):
    if not re.fullmatch(r"[0-9a-zA-Z_-]{1,80}", capture_id):
        raise HTTPException(404, "Recording not found")
    path = _capture_dir(user, "audio") / f"{capture_id}.wav"
    if not path.is_file():
        raise HTTPException(404, "Recording not found")
    return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "no-store"})


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4_000)


@app.post("/v1/edge/speak")
def speak(request: SpeechRequest, _user: User = Depends(local_owner)):
    return Response(synthesize(request.text), media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.post("/v1/edge/screenshots", status_code=201)
async def screenshot(request: Request, user: User = Depends(local_owner), db: Session = Depends(get_db)):
    image = await bounded_body(request, 8 * 1024 * 1024)
    if not image.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(415, "Choose a PNG screenshot")
    capture_id = str(uuid.uuid4())
    directory = Path(os.getenv("THOTH_CAPTURE_DIR", "/data/captures")) / str(user.userId)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{capture_id}.png"
    with path.open("xb") as stream:
        stream.write(image)
    try:
        _put(db, user, "activity", {
            "id": capture_id, "ts": _now(), "kind": "digital", "device": "desktop", "label": "Screenshot saved",
        })
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"id": capture_id}


@app.get("/v1/edge/screenshots/{capture_id}")
def read_screenshot(capture_id: uuid.UUID, user: User = Depends(local_owner)):
    root = Path(os.getenv("THOTH_CAPTURE_DIR", "/data/captures"))
    path = root / str(user.userId) / f"{capture_id}.png"
    if not path.is_file():
        raise HTTPException(404, "Capture not found")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/v1/edge/screen/ocr")
async def screen_ocr(request: Request, _user: User = Depends(local_owner)):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if content_type not in {"image/png", "image/jpeg"}:
        raise HTTPException(415, "Send a PNG or JPEG screenshot")
    image = await bounded_body(request, 8 * 1024 * 1024)
    return {"text": await asyncio.to_thread(read_screen_text, image)}


# --- Remote access (edge brain -> signed-in desktops) ------------------------

def _ssh_state_dir() -> Path:
    d = Path(os.getenv("THOTH_STATE_DIR", "/data/thoth")) / "ssh"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


_ssh_lock = threading.RLock()


def _brain_keypair() -> tuple[Path, Path]:
    with _ssh_lock:
        return _ensure_ssh_keys()


def _ensure_ssh_keys() -> tuple[Path, Path]:
    """Generate the brain's ed25519 keypair once; return (private, public)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    d = _ssh_state_dir()
    priv, pub = d / "id_ed25519", d / "id_ed25519.pub"
    if not priv.exists():
        key = Ed25519PrivateKey.generate()
        priv.write_bytes(key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption()))
        priv.chmod(0o600)
    if not pub.exists():
        key = serialization.load_ssh_private_key(priv.read_bytes(), password=None)
        pub.write_bytes(key.public_key().public_bytes(
            serialization.Encoding.OpenSSH,
            serialization.PublicFormat.OpenSSH) + b" thothcraft-edge-brain\n")
    return priv, pub


@app.get("/v1/edge/ssh-public-key")
def edge_ssh_public_key(user: User = Depends(local_owner)):
    """The brain's SSH public key — signed-in desktops install it so the brain
    can reach them over SSH for remote automation."""
    _, pub = _brain_keypair()
    addresses = os.getenv("THOTH_SSH_SOURCE_IPS", "").split(",")
    return {"public_key": pub.read_text().strip(), "source_addresses": [
        ip for ip in addresses if _private_address(ip)]}


class SshTargetBody(BaseModel):
    ssh_user: str = Field(min_length=1, max_length=64)
    addresses: list[str] = Field(min_length=1, max_length=8)
    port: int = Field(default=22, ge=1, le=65535)
    device_name: str = Field(default="", max_length=128)
    host_public_keys: list[str] = Field(default_factory=list, max_length=8)
    platform: str = Field(default="", max_length=20)


def _private_address(value):
    try:
        addr = ipaddress.IPv4Address(value)
    except (ValueError, TypeError):
        return False
    return any(addr in ipaddress.ip_network(net) for net in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))


def _host_key(value):
    from cryptography.hazmat.primitives.serialization import load_ssh_public_key
    if not isinstance(value, str) or len(value) > 4096 or "\n" in value or "\r" in value:
        return None
    parts = value.split()
    if len(parts) < 2 or parts[0] not in ("ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256"):
        return None
    key = " ".join(parts[:2])
    try:
        load_ssh_public_key(key.encode("ascii"))
    except Exception:
        return None
    return key


def _run_registered(target, command, known_hosts):
    addr, user = target["address"], target["ssh_user"]
    if not _private_address(addr) or not re.fullmatch(r"[a-zA-Z0-9_.][a-zA-Z0-9_.-]{0,63}", user):
        raise ValueError("Invalid SSH registration")
    cmd = ["ssh", "-F", "/dev/null", "-T", "-i", str(_brain_keypair()[0]),
           "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
           "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={known_hosts}",
           "-o", "ConnectTimeout=4", "-o", "ClearAllForwardings=yes",
           "-p", str(target["port"]), "--", user + "@" + addr, command]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    return result.returncode, result.stdout.strip()[:4000]


def _targets():
    path = _ssh_state_dir() / _SSH_TARGETS_FILE
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def registered_check(platform, command):
    rows = [t for t in _targets().values() if t.get("platform") == platform and t.get("verified")]
    if len(rows) != 1:
        raise ValueError("Choose a unique registered device before running this check")
    return _run_registered(rows[0], command, _ssh_state_dir() / _KNOWN_HOSTS_FILE)


def _replace_private(path, content):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        f.write(content)
    Path(f.name).replace(path)


_SSH_TARGETS_FILE = "ssh-targets.json"
_KNOWN_HOSTS_FILE = "known_hosts"


def _write_known_hosts(targets: dict) -> None:
    """Pin every registered host key for its reported addresses — the brain
    then ssh's with StrictHostKeyChecking=yes and no trust-on-first-use."""
    d = _ssh_state_dir()
    lines = []
    for t in targets.values():
        port = t.get("port", 22)
        for key in t.get("host_public_keys") or []:
            parts = key.split()
            if len(parts) < 2 or not parts[0].startswith(("ssh-", "ecdsa-")):
                continue
            for addr in t.get("addresses") or []:
                host = f"[{addr}]:{port}" if port != 22 else addr
                lines.append(f"{host} {parts[0]} {parts[1]}")
    path = d / _KNOWN_HOSTS_FILE
    _replace_private(path, "\n".join(sorted(set(lines))) + ("\n" if lines else ""))


@app.post("/v1/edge/devices/ssh", status_code=201)
def register_ssh_target(body: SshTargetBody, user: User = Depends(local_owner)):
    """Require the actual desktop to prove the host key and account before saving it."""
    if not re.fullmatch(r"[A-Za-z0-9_.][A-Za-z0-9_.-]{0,63}", body.ssh_user):
        raise HTTPException(422, "Invalid SSH account name")
    keys = sorted({key for raw in body.host_public_keys if (key := _host_key(raw))})
    addresses = list(dict.fromkeys(a for a in body.addresses if _private_address(a)))
    if not keys or not addresses or body.platform not in ("windows", "mac", "linux", ""):
        raise HTTPException(422, "Valid host public keys and private IPv4 addresses required")
    name = body.device_name or body.ssh_user
    target = {"ssh_user":body.ssh_user, "port":body.port, "platform":body.platform,
              "host_public_keys":keys, "registered_at":_now()}
    for addr in addresses:
        host = f"[{addr}]:{body.port}" if body.port != 22 else addr
        with tempfile.NamedTemporaryFile("w", dir=_ssh_state_dir()) as pin:
            pin.writelines(f"{host} {k}\n" for k in keys)
            pin.flush()
            try:
                rc, result = _run_registered({**target, "address":addr}, "whoami", pin.name)
            except (OSError, subprocess.TimeoutExpired):
                continue
        if rc == 0 and result.rsplit("\\",1)[-1].casefold() == body.ssh_user.casefold():
            break
    else:
        raise HTTPException(409, "SSH verification failed. Check Remote Login, the firewall and the paired Brain key.")
    with _ssh_lock:
        targets = _targets()
        existing = targets.get(name)
        if existing and existing.get("verified") and not set(keys).intersection(existing["host_public_keys"]):
            raise HTTPException(409, "Host identity changed. Remove the existing registration first.")
        targets[name] = {**target, "address":addr, "addresses":[addr], "verified":True}
        _write_known_hosts(targets)
        _replace_private(_ssh_state_dir() / _SSH_TARGETS_FILE, json.dumps(targets))
    return {"registered": True, "verified": True}


@app.get("/v1/edge/devices/ssh")
def list_ssh_targets(user: User = Depends(local_owner)):
    import json as _json
    try:
        targets = _json.loads((_ssh_state_dir() / _SSH_TARGETS_FILE).read_text())
    except (OSError, ValueError):
        targets = {}
    key, kh = _brain_keypair()[0], _ssh_state_dir() / _KNOWN_HOSTS_FILE
    for name, t in targets.items():
        addr = (t.get("addresses") or [""])[0]
        t["connect"] = (
            f"ssh -i {key} -o UserKnownHostsFile={kh} -o StrictHostKeyChecking=yes "
            f"{t.get('ssh_user')}@{addr} -p {t.get('port', 22)}"
        ) if addr else None
    return {"targets": targets}
