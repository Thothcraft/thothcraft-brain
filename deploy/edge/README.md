# Local Brain

This Compose project runs Brain, PostgreSQL, and llama.cpp on one Linux x86-64 host.
Brain also runs faster-whisper on CPU and uses eSpeak NG for speech synthesis.
Local sessions, activity, conversation transcripts, and fleet state share the
existing Brain APIs. PostgreSQL and the model server have no published ports.
The Railway deployment configuration is independent of this project.

## Install on any Linux desktop (`install.sh`)

`install.sh` sets up the whole stack on a networked Linux desktop — no BLE
provisioning of the host needed. It checks Docker and Git, generates `.env`
secrets, binds the API to `0.0.0.0` so LAN users can reach it, retires the
legacy Bluetooth host so enrolled apps own peripheral discovery,
and starts the Compose stack. Internet access is required for sign-in/OAuth.

```sh
bash deploy/edge/install.sh          # from inside the repo — runs in place
bash deploy/edge/install.sh --uplink # also pair this brain with the cloud
```

Run it outside the repo and it clones `Thothcraft/thothcraft-brain` to
`~/thothcraft/thothcraft-brain` first (`--repo-dir` overrides). Re-running is
safe: existing `.env`/`inference.env` values are preserved. The steps below
document the equivalent manual setup.

## Pair one owner and their devices

Use the matching Hub and cloud API release with Google-bound pairing. An older
cloud release cannot supply the owner binding for a fresh installation.
Run the installer with `--uplink`. At the Brain console, change to
`deploy/edge` and read the short-lived setup code.

```sh
docker compose --profile uplink exec uplink cat /data/pairing-code.txt
```

Sign in to Hub with Google and enter the code in Devices. The local console
provides proof of possession. Discovery and the public pairing status report
only whether a Brain is paired. Keep the code, private uplink state and local
service key out of logs and screenshots. Use HTTPS for the cloud connection.
The uplink pins the Google account binding locally, then the first matching
Google sign-in in the app binds the Firebase UID to the local owner. Other
phones and computers use that same Google account. Keep this data volume
when updating a Brain. Switching owners requires a separate local reset.

The paired desktop app requests OS authorization for remote access and
registers the Brain's public key, the desktop's host keys and private addresses.
Verify a successful connection in the device status before relying on SSH.
A clean Windows install still requires a live test of the elevation and
OpenSSH feature installation. On macOS, allow Remote Login if macOS requests
it. Never copy the Brain's private SSH key to an app. Android uses separate
on-device authorizations in the private build. Keep the LAN API behind an
authenticated TLS endpoint or a trusted loopback tunnel for normal use.

## Start

From this directory, copy `.env.example` to `.env`. Generate separate values
with `openssl rand -hex 32` for the database password and signing key. Keep
the same database password for the lifetime of the volume. Set
`FIREBASE_PROJECT_ID` to the Thothcraft Android `thoth` profile Firebase project ID (`thothcraft`) and leave
`THOTH_LOCAL_OWNER_FIREBASE_UID` blank for a new Hub-bound installation.
For a manually provisioned offline owner, set the verified owner's Firebase
UID explicitly. The app still needs a Google sign-in and a valid ID token.
The local service key is a high-privilege credential for internal components.

Put a GGUF instruction model in `models/assistant.gguf`, or set `THOTH_GGUF` to the first shard of a split model. The current CPU deployment uses Qwen2.5 14B Instruct Q4_K_M. Keep all shards in the same directory. Install a complete
CTranslate2 faster-whisper model in `models/whisper/`. A different GGUF
filename or models directory can be set in `.env`. Brain can serve the
timeline and fleet before the models are ready.

```sh
docker compose config --quiet
docker compose up -d --build
curl -fsS http://127.0.0.1:18000/v1/health
docker compose logs -f brain llm
```

Compose uses `restart: unless-stopped`. With Docker enabled at system boot,
the running stack starts again after a reboot. `docker compose stop` pauses it
with both volumes intact.

In Thothcraft Desktop, use **Continue with Google**. The desktop uses the
Thothcraft OAuth broker for the browser flow and exchanges the Google
credential for a Thothcraft Firebase session. On Windows/Linux run the existing client with
`pnpm dev:thothcraft`. On macOS run `desktop/macos/run-thothcraft-edge.sh`
to build a named bundle with the Android release Firebase project. Phone and desktop data
converge in the same local account when both present tokens for the configured
Firebase UID. Use an authenticated HTTPS reverse proxy for other machines
and set the desktop client’s `THOTH_BRAIN_URL` to that HTTPS origin.

The uplink uses `THOTH_EDGE_ACCESS_KEY` with `POST /v1/edge/session`.
The key grants local owner access. Never ship it in a client bundle.

## Local data

- The `database` volume holds fleet records, timeline events, chat, and
  transcription results.
- The `data` volume holds explicitly saved screenshots under `captures/<user-id>`. The screenshot OCR endpoint extracts text with local Tesseract and does not store the supplied image.
- The models directory is mounted read-only and is independent of the volumes.
- ActivityWatch and Kismet run on the host or another trusted collector. Set
  their URLs to addresses reachable by the Brain container. A collector bound
  solely to host loopback is unreachable via the default Docker host gateway.

## Local Codex for timeline reports and chat

The Codex runner uses a separate fresh Codex home, an isolated working
directory, and an explicit loopback model endpoint. Codex keeps its app-server
process between turns. Report and chat requests use ephemeral threads and run
with read-only permissions. The local Responses adapter removes tool
definitions from the model request, including Codex built-ins. The runner
gives interactive requests priority
over reports and cancels in-flight reports when interactive work arrives.

Install the host units from this directory and prepare
`~/.config/thothcraft/inference.env` from `inference.env.example`. Use the
Vulkan `llama-server` build and existing GPT-OSS-20B MXFP4 GGUF from
`BENCHMARKS.md`. Set `THOTH_CODEX_BIND` to the address resolved by Compose's
`host.docker.internal` entry on this machine. Set `THOTH_CODEX_URL` to
`http://host.docker.internal:18882` and copy the same runner token to
Compose's `.env`. The runner is intended for the private host bridge.
Keep the model endpoints bound to loopback.

```sh
install -d -m 700 ~/.config/thothcraft
install -m 600 inference.env.example ~/.config/thothcraft/inference.env
# Fill in the paths, bind address, and random token in inference.env.
install -d ~/.config/systemd/user
install -m 644 thothcraft-{codex,vulkan,ollama}.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now thothcraft-codex.service thothcraft-ollama.service
docker compose up -d --build brain
```

Ollama runs as a standby and loads the model on demand. With both backends
configured, the runner checks host memory before trying Ollama to avoid loading
two copies under memory pressure. `THOTH_CODEX_FALLBACK_MIN_AVAILABLE_MB`
controls the headroom requirement. For a planned switch to Ollama alone, stop
the Vulkan unit and set `THOTH_CODEX_NATIVE_URL=` in the runner environment.
Where the user
manager needs to start before login, enable lingering for the service account.
The previous Compose llama.cpp endpoint is still used by legacy clients.

## Timeline ingestion and verification

Edge creates the minute, observation, and report tables on startup. Existing
local activity and device-sync recordings from the last 24 hours are projected
into the timeline during startup. The collector loop records system health and
polls configured ActivityWatch, Kismet, and Room1 sources every 15 seconds.
Registered Room1 nodes that use the Edge WebSocket feed contribute observations
through the existing authenticated node channel and its replay protocol.

Give explicitly authorized headless collectors the dedicated write-only
`THOTH_TIMELINE_INGEST_KEY`. They send batches to
`POST /v1/local/timeline/observations` using `X-Timeline-Key` over HTTPS or
a local tunnel. Each observation requires a stable identifier, an ISO timestamp
with an offset, a device, a modality, and a label. Sender IDs are scoped by
device and owner. The response reports how many observations were stored and
how many were duplicates. Regular users read live or historical ranges at
`GET /v1/local/timeline?minutes=60` and can supply an exclusive UTC `end`.

On a separate local Compose project with key-based test sign-in, run
`python3 scripts/check_edge_timeline.py http://127.0.0.1:18093 /path/to/isolated.env --codex`
from the Brain repository. This writes a synthetic late observation, verifies
selected-minute chat, and waits for the associated structured report. Use a
disposable database because the test writes evidence and a chat turn.

### Room node local prediction collection

Set `THOTH_ROOM_NODE_URL` and `THOTH_ROOM_NODE_TOKEN` to pull recent
predictions from a commissioned room node through its authenticated local API.
Use HTTPS or forwarding that terminates at the Brain network namespace's
loopback address. The timeline preserves each prediction's timestamp, device,
model identity, and confidence. Prefer the node's existing authenticated
observation channel when it already terminates at the local Brain.

### macOS collector over SSH

When Edge Brain is loopback-only, install the optional reverse bridge under the
Edge service account. Confirm key-based SSH access and pin the Mac's SSH host
key first.

```sh
install -d -m 700 ~/.config/thothcraft
install -m 600 mac-bridge.env.example ~/.config/thothcraft/mac-bridge.env
# Set THOTH_MAC_TARGET to the authorized Mac account and address.
install -d ~/.config/systemd/user
install -m 644 thothcraft-mac-bridge.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now thothcraft-mac-bridge.service
```

Configure the macOS collector with `http://127.0.0.1:18104` and the dedicated
`THOTH_TIMELINE_INGEST_KEY` through a private configuration file on the Mac.
The LaunchAgent samples the foreground application once per minute and queues
observations locally when the SSH bridge reconnects or Edge Brain is down.


## Persistent Thoth models

For the local Ollama profile, use `THOTH_CHAT_TRANSPORT=ollama`,
`THOTH_PLANNER_TRANSPORT=ollama`, a container-reachable private
`THOTH_CHAT_URL` ending in `/v1` and `THOTH_CHAT_MODEL=qwen3.5:4b`.
The conversation router and planner use native structured responses with
thinking disabled. Set `THOTH_CONTEXT_TRANSPORT=ollama` to summarize up to
ten recent sensor groups on startup and timer cycles. This mode can only
update summaries and cite observed events. Map inference runs separately
on the periodic timer, at most hourly. Questions, interest matches and
other explicit triggers retain full reasoning. Known host checks use
fixed commands with output checks.
Use OpenJiuwen with `qwen3.5:35b` on local Ollama for screen actions.
Each decision and independent verification runs through an isolated worker.
Whisper handles transcription. Set THOTH_WHISPER_MODEL to a local CTranslate2
directory under /models. For multilingual capture use the multilingual small
weights. A larger model can increase warm latency on CPU. For Google Drive
and Calendar, set THOTH_GOOGLE_CLIENT_ID to the Google Auth Platform desktop
client ID. PKCE is mandatory in this connector. Set THOTH_GOOGLE_CLIENT_SECRET
only if required by the registered desktop client. Keep these settings in
the owner-only environment file. Each user grants access in their own app.
 The conversation model also handles scheduling
and summaries. Keep all model endpoints private.

On a machine with limited GPU memory, install the user units
`thothcraft-chat.service`, `thothcraft-chat-bridge.service` and
`thothcraft-chat-bridge.socket`. Set the socket address to this installation’s
private Docker gateway before enabling the socket. Set THOTH_CHAT_URL,
THOTH_REASON_URL and THOTH_LOCAL_LLM_URL to the gateway on port 11435 with
the /v1 suffix. Set THOTH_CODEX_OLLAMA_URL to http://127.0.0.1:11435/v1 and
THOTH_CODEX_NATIVE_URL to an empty string in the private inference environment.
The vision service remains on port 11434. The old GGUF service is opt-in.

### Owner integrations

Project administration is separate from the Firebase user identity and each
owner’s connected accounts. Keep the existing Firebase project ID and app
registrations. Configure project-owned desktop Google OAuth credentials in the
private Brain environment. Configure a GitHub OAuth app with device flow enabled
and a Microsoft public client with delegated User.Read and Files.Read permissions.
Browser shortcuts open the service in its own session. Disconnect removes local
credentials. Revoke remote grants on the provider’s security page when needed.

Run `bash deploy/edge/obsidian-sync.sh connect` in a private local terminal to
sign in through the official Obsidian Headless client and choose an existing
remote vault. The initial sync must succeed before enabling continuous sync.
The Brain can create new Markdown files only in the selected vault. Use
`obsidian-sync.sh status` to verify the service or `obsidian-sync.sh stop` to
stop it. Overleaf supports discovery of existing Git checkouts and their project
links. Place each checkout directly under the shared Thothcraft directory.

See ../../docs/thoth-runtime.md for API details, policies and client migration.
The new streaming gateway requires a direct trusted connection to Edge Brain;
the existing cloud relay is HTTP request/response only and does not yet tunnel
the new audio WebSocket or live SSE. Released mobile profiles pinned to cloud
require additional secure relay work; test with a supported direct Edge debug
profile in the meantime.

## Consented live Ubuntu desktop (WebRTC)

Run the host in the **logged-in graphical session**, not inside the Brain
container or as root. GNOME/Wayland uses a RemoteDesktop + ScreenCast portal
session, a PipeWire stream, and the portal's D-Bus input methods. Select one
monitor and grant keyboard/mouse explicitly if desired. Other desktop
environments need compatible XDG portals and are not assumed supported.

```bash
sudo apt install python3-venv python3-gi gir1.2-gstreamer-1.0 \
  gir1.2-gst-plugins-base-1.0 gstreamer1.0-pipewire \
  gstreamer1.0-plugins-base xdg-desktop-portal xdg-desktop-portal-gnome

python3 -m venv --system-site-packages ~/.local/share/thothcraft/live-desktop-venv
~/.local/share/thothcraft/live-desktop-venv/bin/pip install -r deploy/edge/live-desktop-requirements.txt
# THOTH_EDGE_ACCESS_KEY: locally enrolled Brain key, do not type it into logs.
read -rs -p 'Local Brain key: ' THOTH_EDGE_ACCESS_KEY; echo
export THOTH_EDGE_ACCESS_KEY
~/.local/share/thothcraft/live-desktop-venv/bin/python deploy/edge/live-desktop-host.py --control --agent
unset THOTH_EDGE_ACCESS_KEY
```

The host defaults to the Edge compose loopback port 18000; set
`THOTH_EDGE_URL` (or `THOTH_EDGE_PORT`) for an alternate deployment.
Without `--control`, this is view-only. Without `--agent`, no screenshots are
supplied to the agent. Ctrl+C, portal revocation, logout or lease expiry ends
the sharing session. To start on graphical login, copy the Python host into
`~/.local/share/thothcraft/live-desktop-host.py`, the provided user service
into `~/.config/systemd/user/`, and create a mode-0600
`~/.config/thothcraft/live-desktop.env` with the local key and
`THOTH_DESKTOP_FLAGS=--control --agent` (omit either flag to disable that
capability). Then run `systemctl --user daemon-reload` and
`systemctl --user enable --now thothcraft-live-desktop.service`. The portal
may ask again after restart; no lock-screen or permission bypass is attempted.

From the signed-in Electron app, open Devices → Edge Brain → Live desktop →
View desktop. Take control explicitly to send keys/pointer; Release control
or Disconnect stops input. One viewer at a time. View-only streaming allows the agent to continue;
Take control pauses agent input until Release control or Disconnect. The owner must still avoid simultaneous physical and injected
input. Audio, multiple monitors, native macOS UI and automatic physical input
arbitration are not part of this first implementation.

Direct LAN WebRTC requires no TURN. For off-LAN access configure a reachable
HTTPS Brain endpoint for the viewer, and set Brain
`THOTH_WEBRTC_ICE_SERVERS` to a JSON array of standard ICE server objects
(e.g. STUN and authenticated TURN). The Brain relays SDP only, not video; use
trusted TURN infrastructure. This server runs one worker, as the signaling
leases and latest optional JPEG are intentionally volatile.

The agent can request fresh, opt-in JPEGs at
`GET /v1/edge/remote-desktop/agent/snapshot` and send validated normalized
mouse/key/scroll events to `POST /v1/edge/remote-desktop/agent/input` with the
existing owner authorization. An accepted event is queued, not proof of
execution; always verify the next snapshot. Runtime cognition gets only OCR
text from a fresh frame, and only while the optional agent mode is enabled.
For owner-approved closed-loop GUI tasks, configure `THOTH_VISION_URL` and
`THOTH_VISION_MODEL` with an image-capable, local OpenAI-compatible endpoint
(GPT-OSS is a text model). The `desktop.task` template requests approval for
one specific goal, then observes, acts, and observes again. It stops on human
control takeover, lost frames, uncertainty or the configured action and time limits.
It does not send screenshots to a hosted provider. Text entry assumes a US
keyboard layout. Task completion is model-observed and should be reviewed by
the owner; arbitrary background mouse/keyboard actions are not enabled.
