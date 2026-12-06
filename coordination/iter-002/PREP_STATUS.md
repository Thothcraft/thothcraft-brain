# Thothcraft Edge Brain — Machine Preparation Status

Prepared: 2026-12-06. Verified state of this machine before the autonomous
engineering iteration. Do not re-verify items marked OK unless something
behaves unexpectedly.

**Update 2026-12-06 (benchmark pass):** Inference benchmarking is DONE — see
`BENCHMARKS.md`. Key results: Vulkan works on the 780M (llama.cpp b13026
prebuilt binaries at `~/llama-vulkan/`); gpt-oss:20b = 450 t/s prompt / ~13 t/s
gen (4× the 14B baseline); `codex exec --oss --local-provider ollama` verified
end-to-end with tool calls using a minimal CODEX_HOME. All three candidate
models pulled. The revised agent prompt is `PROMPT_V2.md`.

## Hardware (verified)

- AMD Ryzen 9 8945HS, 8 cores / 16 threads
- Radeon 780M iGPU (HawkPoint1, PCI 1002:1900), `amdgpu` driver loaded
- 41 GiB RAM (8 GiB swap — swap was ~6 GiB in use during prep; watch memory pressure)
- 915 GB NVMe, ~761 GB free
- `/dev/dri/renderD128` present; user `gad` has ACL `rw` — GPU compute usable WITHOUT render-group membership

## Toolchain (verified present)

| Tool | Version / Location |
|---|---|
| git | 2.53.0 |
| docker | 29.1.3 (user in `docker` group, `docker ps` works) |
| docker compose | v2, works |
| node | v22.17.0 |
| pnpm | 12.26.0 (`~/.local/bin/pnpm` symlink -> `~/.local/node/bin/pnpm`) |
| uv | 0.13.12 |
| codex | codex-cli 0.174.0, authenticated (`~/.codex/auth.json`) |
| flutter | 3.50.1 stable (`~/.local/bin/flutter`) |
| firebase CLI | `~/.local/node/bin/firebase` |
| ollama | 0.40.21 user-level install at `~/.local/ollama`, `ollama` on PATH. NOT a systemd service — start with `OLLAMA_MODELS=~/.local/share/ollama/models ollama serve` |
| adb | platform-tools 37.0.3 at `~/platform-tools`, symlinked to `~/.local/bin/adb` |
| tesseract | 5.5.0 at `~/.local/bin/tesseract` (user install, not the apt package) |
| python | 3.14.4 |
| jq, wget, ssh client, pciutils | present |
| PipeWire/WirePlumber | running; mic source `Ryzen HD Audio Analog Stereo`, HDMI sink present |
| Bluetooth | adapter `gad-c`, powered on |

## Still-missing apt packages (need sudo; user must run)

```
sudo apt update
sudo apt install -y curl build-essential cmake ninja-build pkg-config \
  ffmpeg tesseract-ocr vulkan-tools libvulkan-dev android-tools-adb
```

- `vulkan-tools` missing => `vulkaninfo` unavailable; RADV ICD (`radeon_icd.json`)
  and `libvulkan_radeon.so` ARE installed, so Vulkan should work once verified.
- `build-essential`/`cmake`/`ninja`/`pkg-config`/`ffmpeg`/`libvulkan-dev` needed
  to build llama.cpp Vulkan natively.
- `tesseract-ocr` apt pkg missing but a user-local tesseract 5.5.0 works.
- apt `android-tools-adb` missing but platform-tools adb works.

## Optional group change (user must run + re-login)

`gad` is in `docker` but not `render`/`video`. NOT required — ACL on
`renderD128` already grants rw. Only needed if something bypasses ACLs:

```
sudo usermod -aG render,video gad   # then log out/in
```

## Running stack (verified live)

`deploy/edge/compose.yaml` in thothcraft-brain, stack `thothcraft-local`:

- `thothcraft-local-brain-1` — healthy, http://127.0.0.1:18000 (edge profile)
- `thothcraft-local-llm-1` — llama-server, CPU-only, Qwen2.5-14B Q4_K_M,
  ctx 32768, threads 16, alias `local`, shares brain netns at 127.0.0.1:18881
  (NOT exposed on host). `GET /v1/models` inside the netns returns the `local` model.
- `thothcraft-local-db-1` — postgres:16-alpine, healthy
- `thothcraft-edge-smoke-db-1` — postgres smoke-test db, healthy
- Models dir: `/home/gad/.local/share/thothcraft/models` (qwen2.5-14b GGUF + whisper)
- `deploy/edge/.env` present (THOTH_MODELS_DIR, THOTH_GGUF, ctx/threads set)
- NO MQTT broker in the stack; no ollama/11434 listener by default

## GitHub access

- SSH push/pull works: `git@github.com:Thothcraft/*` as user `gadm21` — OK for branches
- `gh` CLI token in keyring is INVALID — `gh auth login -h github.com` needed if
  the agent must create PRs via gh (or use web UI)
- No global git user.name/user.email set — repo-level identity may be needed for commits

## Repository state at prep time (fetched)

| Repo | Branch | State |
|---|---|---|
| thothcraft-brain | codex/local-activity-tasks | clean, in sync with origin |
| thothcraft-apps | fix/room-ble-setup-beacon | 2 modified firmware bins; **8 commits AHEAD of origin — unpushed work, preserve** |
| thothcraft-iot | fix/thoth-prov-adv-props | clean, in sync |
| whispy | main | clean except untracked `packages/whispy/uv.lock` |
| website | main | clean, in sync |
| (extra) | `team/` dir exists in workspace — not one of the five repos |

AGENTS.md exists in thothcraft-apps and thothcraft-iot (check each repo for more).

## Devices (verified)

- Android phone: CONNECTED and authorized via adb — `R58M52DJ56E`
- Room1: LIVE at `http://10.0.0.23:5000` — serves the "Thoth Node" dashboard;
  API endpoints return `{"error":"unauthorized"}` (auth required — find the
  token mechanism in `thothcraft-iot/firmware/room-node/thoth/local_api/`).
- PineTime: present, BLE-connected to the phone (not directly on LAN — by design).
- ESP32: excluded this iteration per user.
- MacBook: `gadmohamed@10.0.0.60` — SSH port OPEN, host key accepted; key auth
  NOT yet set up (see below for the one-time ssh-copy-id step).
- Phone: on main WiFi (GPP1955 / 10.0.0.230).
- iPhone: not verifiable from this machine.
- LAN note: Room1 was in the ARP-visible set but at .23 — earlier port probe
  of .23 predates its full boot presumably.
- PineTime: present, BLE-connected to the phone (not directly on LAN — by design).
- ESP32: excluded this iteration per user.
- MacBook: exists; requires Remote Login enabled + `ssh-copy-id` (see below).
- iPhone: not verifiable from this machine.
- LAN scan of 10.0.0.0/24: 12 client devices respond to ARP but none expose
  22/1883/5000/5001/8000/8123 — mostly phones/TVs presumably.

## Ollama pre-pull

`gpt-oss:20b` pull was in progress at handoff (`OLLAMA_MODELS=~/.local/share/ollama/models`,
~3.8 GiB downloaded, ollama serve running as user). Complete remaining pulls with:

```
OLLAMA_MODELS=~/.local/share/ollama/models ollama pull qwen3.5:9b
OLLAMA_MODELS=~/.local/share/ollama/models ollama pull qwen3.5:4b
```

(model tag availability should be verified — pull errors are informative, not fatal)

## Known cautions for the engineering agent

- Do NOT commit over thothcraft-apps' 8 unpushed commits or its modified firmware files.
- The llm container is CPU-only and shares the brain netns — GPU inference
  benchmarking will need a new service or host-native llama.cpp Vulkan build.
- Heavy swap usage observed; the 14B Q4_K_M + 32K ctx already consumes much of RAM.
  Check `free -h` before loading additional models concurrently.
- `curl` is absent — use `wget -qO-` in scripts until apt packages are installed.
- Corepack's pnpm shim was broken and is bypassed via `~/.local/bin/pnpm` symlink;
  if pnpm behaves oddly, check `which pnpm` first.
