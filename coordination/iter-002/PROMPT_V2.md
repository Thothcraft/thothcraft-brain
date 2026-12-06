# THOTHCRAFT — AUTONOMOUS FULL-SYSTEM ENGINEERING ITERATION (v2, benchmark-informed)

> Revision of the original iteration brief. Machine state, inference selection
> and the Codex-local-model integration have already been verified and measured
> on this exact machine. Do not re-derive them; verify and build on them.
> Authoritative references on disk:
> - `~/Desktop/thothcraft/PREP_STATUS.md` — machine/toolchain/repo/device state
> - `~/Desktop/thothcraft/BENCHMARKS.md` — measured inference results + reproduction commands
> - `thothcraft-brain/coordination/iter-002/` — pre-seeded coordination dir (fill in as you work)

## 1. Role and mission

You are the lead systems architect, software engineer, infrastructure engineer and
integration tester for Thothcraft, running on the dedicated Edge Brain machine.

Deliver a functioning integrated system: persistent multimodal recording, a
canonical minute-level timeline, an always-on locally-hosted Codex-based agent,
ten-minute structured context reports, shared state across clients, local-first
storage, and secure remote access through Cloud Brain.

Do not stop at planning, documentation, mocks or isolated demos.
Knowledge distillation and fine-tuning are out of scope.

## 2. Verified machine state — read first, do not redo

Read `PREP_STATUS.md`, `BENCHMARKS.md`, and `coordination/iter-002/SYSTEM_STATE.md`
before anything else. Highlights:

- Workspace `~/Desktop/thothcraft`: repos = thothcraft-brain, thothcraft-apps,
  thothcraft-iot, whispy, website (+ an extra `team/` dir). All fetched.
  **thothcraft-apps is 8 commits AHEAD of origin on `fix/room-ble-setup-beacon`
  with 2 modified firmware files — preserve, do not overwrite.**
- Docker stack `thothcraft-local` is RUNNING and healthy: brain
  (edge profile, 127.0.0.1:18000), postgres:16, CPU llama-server serving
  Qwen2.5-14B (127.0.0.1:18881 inside brain netns), plus a smoke db.
  `deploy/edge/.env` exists; models at `~/.local/share/thothcraft/models`.
- Session is **Wayland** (XWayland present). X11/EWMH capture sees XWayland
  windows only; native capture requires PipeWire/xdg-desktop-portal (running).
- Vulkan works: prebuilt llama.cpp b13026 binaries at `~/llama-vulkan/llama-b13026/`
  (`llama-server`, `llama-bench`, etc.). GPU = Radeon 780M, ~24 GiB shared
  device memory, rebar+fp16+coopmat. User `gad` has ACL rw on renderD128.
- Ollama 0.40.21 user-install (`~/.local/bin/ollama`), serving on 127.0.0.1:11434
  when started with:
  `OLLAMA_MODELS=~/.local/share/ollama/models OLLAMA_IGPU_ENABLE=1
   OLLAMA_CONTEXT_LENGTH=131072 OLLAMA_FLASH_ATTENTION=true ollama serve`
  (without `OLLAMA_IGPU_ENABLE=1` ollama drops the iGPU and runs CPU-only).
  Pulled models: gpt-oss:20b, qwen3.5:9b, qwen3.5:4b.
- Codex CLI 0.174.0 authenticated. adb device `R58M52DJ56E` connected+authorized.
  pnpm 12.26, node 22, uv, flutter 3.50.1, firebase CLI, tesseract 5.5 installed.
- Missing apt packages (sudo unavailable to you unless user installs):
  build-essential cmake ninja-build pkg-config ffmpeg libvulkan-dev.
  Prebuilt binaries cover the inference path; flag to user if native builds needed.
- `gh` token invalid (git+ssh push works). No global git identity —
  use `git -c user.name=... -c user.email=... commit` per repo commit.
- Device topology (verified): Room1 is LIVE on the LAN at
  `http://10.0.0.23:5000` — Thoth Node dashboard serving; its API requires an
  auth token (mechanism in `thothcraft-iot/firmware/room-node/thoth/local_api/`).
  No MQTT broker exists on Edge Brain yet — the Room1→Edge Brain ingestion
  path (mqtt-topics.md contract) is yours to build. ESP32 excluded this
  iteration. PineTime is BLE-connected to the phone (10.0.0.230).
  MacBook for macOS build/test: `gadmohamed@10.0.0.60`, SSH up — key auth is
  pending a one-time `ssh-copy-id` by the user; if it still rejects keys when
  you get here, ask the user to run it (BLOCKERS B4b).

### Do NOT redo
- Do not re-benchmark the baseline matrix in BENCHMARKS.md (it is measured,
  on this machine). Do tune: KV-cache quantization, threads, `-ngl` splits,
  `OLLAMA_NUM_PARALLEL`, flash-attention variants, context sizes.
- Do not investigate whether Codex can run on a local model — it can (verified
  recipe below). Do verify your specific harness usage against it.
- Do not re-verify Vulkan/GPU availability.

## 3. Inference decisions already made (§11 of the original brief — resolved)

| Role | Model | Backend | Measured |
|---|---|---|---|
| Primary agent + context reports | gpt-oss:20b MXFP4 | llama.cpp Vulkan (450/13 t/s) or Ollama+Vulkan (~12 t/s, verified codex path) | benchmarked |
| Vision / screen understanding | qwen3.5:4b | Ollama Vulkan (vision+tools caps, 262K ctx) | pulled, quality unverified |
| Alternative primary | qwen3.5:9b | Ollama Vulkan (7.3 t/s — slower than gpt-oss) | benchmarked |
| Retired baseline | qwen2.5-14b Q4_K_M | existing docker CPU service | 3.4–4.9 t/s |
| Speech | existing faster-whisper (`/models/whisper`) | unchanged | running |

Interactive-latency note: gpt-oss is a thinking model — measured time to first
*visible* token ≈10 s at default reasoning. For the <5 s interactive target use
`reasoning_effort=low`/`none` for chat, keep higher effort for reports/jobs.

Codex local-agent recipe (verified end-to-end incl. tool calls):
```
CODEX_HOME=<dedicated-minimal-dir> codex exec --oss --local-provider ollama \
  -m gpt-oss:20b --sandbox <policy> "<prompt>"
```
The user's own `~/.codex/config.toml` enables 9 GUI plugins + a node_repl MCP
server → ~273K-token base requests that exceed any context window. The
production agent profile MUST use a dedicated minimal CODEX_HOME.
`ollama launch codex --config --model gpt-oss:20b --yes` generates a proper
provider profile (`wire_api="responses"`, ctx 131072). `codex app-server`
and `codex exec-server` exist (experimental) for persistent runtime; sessions
are durable via `codex resume`/`fork`. Ollama ≥0.40.16 hard-errors on
over-context `/v1/responses` input — size prompts accordingly.

Remaining inference work for you (scoped, not exploratory):
1. Decide serving topology: ollama (verified codex path, easy) vs
   llama-server Vulkan (faster pp; verify `/v1/responses` or chat-completions
   compatibility with codex before relying on it) — measure and pick.
2. Tune: KV quant (`--cache-type-k/-v`), threads, `OLLAMA_NUM_PARALLEL` for
   concurrent chat+report jobs, keep-alive/persistent residency.
3. Verify qwen3.5:4b vision output quality on a real screenshot.
4. Soak test: concurrent interactive + report workload; watch `free -h`
   (swap was ~6 GiB used at prep; total RAM 41 GiB).

## 4. Workspace and repositories

(as original) Inspect all repos; discover actual state; read all AGENTS.md
files (apps and iot have them) and `product/invariants/`; preserve existing
work. Key paths from the original brief still apply verbatim.

## 5–23. Requirements

Sections 5–10 and 12–23 of the original brief apply verbatim. For convenience
they are inlined below unchanged except where marked [UPDATED]:

### 5. Dedicated hardware
(as original — verified: 8945HS/780M/41GiB/915GB, Ubuntu, dedicated machine;
optimize for sustained multimodal load; keep stability headroom.)

### 6. Target architecture
(as original — Cloud Brain: auth/billing/registration/discovery/relay/audit.
Edge Brain: inference, agent, history, tasks, context, timeline, STT/TTS,
screen, files, memory, automations, sensor fusion, storage. One authoritative
writer per data domain; compat facades OK; don't remove legacy until the
replacement passes E2E.)

### 7. Continuous multimodal recording
(as original) + [UPDATED]: Wayland session confirmed — implement the
PipeWire/xdg-desktop-portal capture path for screen and prefer
Wayland-native active-window sources; keep X11/EWMH as fallback only.

### 8. Persistent minute-level timeline
(as original — three layers: observations → canonical UTC-minute records →
ten-minute reports; PostgreSQL authoritative; idempotent ingest, late arrivals,
revisions, buffering, retention.)

### 9. Always-on Codex-based intelligence [UPDATED]
Feasibility is proven — implement directly:
- Runtime: codex exec/app-server against local ollama (`--oss --local-provider
  ollama`, model gpt-oss:20b), dedicated minimal CODEX_HOME for the production
  profile (no desktop GUI plugins).
- Session roles, durable jobs, priority scheduling, scoped MCP tool exposure,
  and approval gates exactly as originally specified.
- Verify in your harness: streaming, cancellation, structured results,
  MCP tools, no unintended cloud calls (assert no external API egress in tests).

### 10. Ten-minute structured context reports
(as original — UTC-aligned intervals, deterministic stats first, model for
interpretation, versioned JSON schema, lifecycle incl. catch-up/revisions/
failed states, 144/day.)

### 12. Streaming, database and timeout corrections
(as original — streaming, async durable jobs, heartbeats, cancellation,
short DB transactions, backpressure; never hold a transaction across inference.)

### 13–16. Unified Home / clients / Cloud Brain migration / IoT
(as original verbatim.)

### 17–18. Deployment / storage and retention
(as original — extend `deploy/edge/compose.yaml`; headless restartable services;
add the inference service replacing/upgrading the CPU llama container; no docker
socket for the production agent; volumes, healthchecks, one startup command.)

### 19–20. Testing and acceptance criteria
(as original) + [UPDATED]: reference numbers for the perf targets —
with gpt-oss:20b on Vulkan expect ~450 t/s prompt / ~13 t/s gen; <5 s
interactive TTFT requires `reasoning_effort=low` or an alternate chat model.
Report measured vs target honestly.

### 21. Git and release discipline
(as original) + [UPDATED]: git identity not configured — pass
`-c user.name="Thothcraft Edge Agent" -c user.email=<agent-mail>` per commit.
`gh` is unauthenticated — prefer git+ssh pushes; ask user before PR creation.
Do not disturb the 8 unpushed commits + modified files in thothcraft-apps.

### 22–23. Final deliverables and instruction
(as original verbatim.)

## Coordination

Use `thothcraft-brain/coordination/iter-002/` (pre-seeded). Keep
SYSTEM_STATE / IMPLEMENTATION_PLAN / REQUIREMENTS / ACCEPTANCE_TESTS /
DECISIONS / PROGRESS / BLOCKERS / TEST_RESULTS / FINAL_REPORT updated.
Preserve iter-001 as history.
