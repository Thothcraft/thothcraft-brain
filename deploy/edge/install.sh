#!/usr/bin/env bash
# install.sh — Edge Brain installer for any Linux desktop.
#
# The host is assumed to be a networked desktop: it needs internet access for
# sign-in/OAuth, and it serves the Brain API to users on the local network.
# Bluetooth peripherals belong to enrolled apps. The Brain runs no BLE host.
#
# Usage:
#   curl -fsSL <raw-url>/deploy/edge/install.sh | bash        # fresh machine
#   bash deploy/edge/install.sh                              # inside the repo
#
# Options:
#   --repo-dir <path>   Clone location when not run inside the repo
#                       (default: ~/thothcraft/thothcraft-brain)
#   --uplink            Also start the edge→cloud uplink profile (app works
#                       from outside the LAN)
#   --skip-docker       Skip compose up (env/units only)
#   --help
set -euo pipefail

REPO_URL="https://github.com/Thothcraft/thothcraft-brain.git"
REPO_DIR="${HOME}/thothcraft/thothcraft-brain"
EDGE_PORT=18000
WITH_UPLINK=0
SKIP_DOCKER=0

while [ $# -gt 0 ]; do
  case "$1" in
    --repo-dir) REPO_DIR="$2"; shift 2 ;;
    --uplink) WITH_UPLINK=1; shift ;;
    --skip-docker) SKIP_DOCKER=1; shift ;;
    --help|-h)
      sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mWARN:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

rand32() {
  if have openssl; then openssl rand -hex 32
  else head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'
  fi
}

# --- 1. prerequisites -------------------------------------------------------
info "Checking prerequisites"
have docker || die "docker not found — install Docker Engine: https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 || die "docker compose plugin missing"
docker ps >/dev/null 2>&1 || die "docker daemon unreachable for $USER — add yourself to the docker group: sudo usermod -aG docker $USER (then log out/in)"
have git || die "git not found"
# --- 2. repo ----------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/compose.yaml" ]; then
  EDGE_DIR="$SCRIPT_DIR"
  BRAIN_REPO="$(cd "$EDGE_DIR/../.." && pwd)"
  info "Running in place: $BRAIN_REPO"
else
  BRAIN_REPO="$REPO_DIR"
  if [ -d "$BRAIN_REPO/.git" ]; then
    info "Updating $BRAIN_REPO"
    git -C "$BRAIN_REPO" pull --ff-only
  else
    info "Cloning $REPO_URL -> $BRAIN_REPO"
    mkdir -p "$(dirname "$BRAIN_REPO")"
    git clone "$REPO_URL" "$BRAIN_REPO"
  fi
  EDGE_DIR="$BRAIN_REPO/deploy/edge"
fi

ENV_FILE="$EDGE_DIR/.env"
CONF_DIR="$HOME/.config/thothcraft"
INFERENCE_ENV="$CONF_DIR/inference.env"
mkdir -p "$CONF_DIR" "$HOME/.local/state/thothcraft" "$HOME/Thothcraft"

# --- 3. compose .env --------------------------------------------------------
if [ -f "$ENV_FILE" ]; then
  info "Keeping existing $ENV_FILE"
else
  info "Generating $ENV_FILE (random secrets)"
  {
    echo "THOTH_DB_PASSWORD=$(rand32)"
    echo "THOTH_EDGE_ACCESS_KEY=$(rand32)"
    echo "THOTH_SIGNING_KEY=$(rand32)"
    echo "THOTH_TIMELINE_INGEST_KEY=$(rand32)"
    echo "FIREBASE_PROJECT_ID=thothcraft"
    echo "THOTH_LOCAL_OWNER_FIREBASE_UID="
    echo "THOTH_EDGE_PORT=$EDGE_PORT"
    echo "THOTH_BIND_IP=0.0.0.0"
    echo "THOTH_MODELS_DIR=./models"
    echo "THOTH_GGUF=assistant.gguf"
    echo "THOTH_LLM_CONTEXT=8192"
    echo "THOTH_CHAT_URL=http://host.docker.internal:11434/v1"
    echo "THOTH_CHAT_MODEL=qwen3.5:4b"
    echo "THOTH_REASON_URL=http://host.docker.internal:11434/v1"
    echo "THOTH_REASON_MODEL=qwen3.5:4b"
    echo "THOTH_VISION_MODEL=qwen3.5:35b"
  } > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
fi
# Serve the LAN regardless of any older loopback bind.
if grep -q '^THOTH_BIND_IP=' "$ENV_FILE"; then
  sed -i 's/^THOTH_BIND_IP=.*/THOTH_BIND_IP=0.0.0.0/' "$ENV_FILE"
else
  echo "THOTH_BIND_IP=0.0.0.0" >> "$ENV_FILE"
fi
grep -q '^THOTH_TIMELINE_INGEST_KEY=.\+' "$ENV_FILE" || {
  KEY="$(rand32)"
  grep -q '^THOTH_TIMELINE_INGEST_KEY=' "$ENV_FILE" \
    && sed -i "s/^THOTH_TIMELINE_INGEST_KEY=.*/THOTH_TIMELINE_INGEST_KEY=$KEY/" "$ENV_FILE" \
    || echo "THOTH_TIMELINE_INGEST_KEY=$KEY" >> "$ENV_FILE"
}
# shellcheck disable=SC1090
set -a; . "$ENV_FILE"; set +a
: "${FIREBASE_PROJECT_ID:=thothcraft}"

# --- 4. inference.env for local services -----------------------------------------
# Update keys in place — the file may already hold codex/ollama settings.
set_env() { # set_env <file> <KEY> <value>
  if grep -q "^$2=" "$1" 2>/dev/null; then
    sed -i "s|^$2=.*|$2=$3|" "$1"
  else
    echo "$2=$3" >> "$1"
  fi
}
touch "$INFERENCE_ENV"
info "Updating $INFERENCE_ENV"
if [ -z "${THOTH_SSH_SOURCE_IPS:-}" ]; then
  set_env "$ENV_FILE" THOTH_SSH_SOURCE_IPS "$(hostname -I | tr ' ' '\n' | grep -E '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.|100\.(6[4-9]|[789][0-9]|1[01][0-9]|12[0-7])\.)' | paste -sd, - || true)"
fi
set_env "$INFERENCE_ENV" THOTH_BRAIN_REPO "$BRAIN_REPO"
set_env "$INFERENCE_ENV" THOTH_BRAIN_API "http://127.0.0.1:${THOTH_EDGE_PORT:-$EDGE_PORT}"
set_env "$INFERENCE_ENV" THOTH_TIMELINE_INGEST_KEY "${THOTH_TIMELINE_INGEST_KEY}"
chmod 600 "$INFERENCE_ENV"

# Retire the previous central on upgrades. Leave the unit available for rollback.
if command -v systemctl >/dev/null && systemctl --user cat thoth-brainlink.service >/dev/null 2>&1; then
  systemctl --user disable --now thoth-brainlink.service || warn "Unable to stop legacy Bluetooth host"
fi

# --- 6. firewall (best effort) ----------------------------------------------
if have ufw && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "${THOTH_EDGE_PORT:-$EDGE_PORT}/tcp" >/dev/null 2>&1 \
    && info "ufw: opened ${THOTH_EDGE_PORT:-$EDGE_PORT}/tcp" \
    || warn "ufw is active — open the port manually: sudo ufw allow ${THOTH_EDGE_PORT:-$EDGE_PORT}/tcp"
fi

# --- 7. compose -------------------------------------------------------------
if [ "$SKIP_DOCKER" -eq 0 ]; then
  cd "$EDGE_DIR"
  PROFILES=()
  [ "$WITH_UPLINK" -eq 1 ] && PROFILES=(--profile uplink)
  info "Building + starting the Brain stack (this can take a while the first time)"
  docker compose "${PROFILES[@]}" up -d --build
  info "Waiting for Brain health"
  for i in $(seq 1 40); do
    if curl -fsS "http://127.0.0.1:${THOTH_EDGE_PORT:-$EDGE_PORT}/v1/health" >/dev/null 2>&1; then
      break
    fi
    sleep 3
  done
  curl -fsS "http://127.0.0.1:${THOTH_EDGE_PORT:-$EDGE_PORT}/v1/health" \
    || warn "Brain did not become healthy — check: docker compose logs brain"
fi

# --- 8. summary --------------------------------------------------------------
LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
info "Edge Brain installed."
cat <<EOF

  Local URL : http://127.0.0.1:${THOTH_EDGE_PORT:-$EDGE_PORT}
  LAN URL   : http://${LAN_IP:-<host-ip>}:${THOTH_EDGE_PORT:-$EDGE_PORT}

  Phone/desktop apps: sign in with Google, then point them at the LAN URL.
  Pair Room1, watch and necklace in the phone app.
  For uplink setup, enter the local one-time code in Hub → Devices.
  Display it here with: docker compose --profile uplink exec uplink cat /data/pairing-code.txt

  Sign into the app with the same Google account to finish enrollment.
  For an offline deployment, configure THOTH_LOCAL_OWNER_FIREBASE_UID in $ENV_FILE.

  Models: place a GGUF in $EDGE_DIR/models/assistant.gguf and a
  faster-whisper model in models/whisper/ for local inference.

  Services:
    (cd "$EDGE_DIR" && docker compose ps)   # brain + db (+llm, uplink)

EOF
