# SYSTEM_STATE — iter-002 baseline (pre-seeded by prep session, 2026-12-06)

`[live]` verified on the box · `[repo]` from the git tree · `[bench]` measured.

The authoritative machine inventory lives in
`~/Desktop/thothcraft/PREP_STATUS.md` and measured inference results in
`~/Desktop/thothcraft/BENCHMARKS.md`. Do not re-run baseline benchmarks
unless tuning; those numbers were produced on this machine on 2026-12-06.

## Verified facts the implementation may rely on `[live]`/`[bench]`

- Wayland session (`XDG_SESSION_TYPE=wayland`, `WAYLAND_DISPLAY=wayland-0`,
  XWayland `:0` also present). X11/EWMH capture sees XWayland windows only —
  native Wayland apps need the PipeWire/xdg-desktop-portal path (portal is running).
- Vulkan on 780M works out of the box (RADV, rebar, ~24 GiB device memory).
  Prebuilt llama.cpp b13026 `ubuntu-vulkan-x64` binaries at `~/llama-vulkan/llama-b13026/`.
- Ollama 0.40.21 user-level at `~/.local/ollama`, models at
  `~/.local/share/ollama/models`. Serve recipe:
  `OLLAMA_IGPU_ENABLE=1 OLLAMA_CONTEXT_LENGTH=131072 OLLAMA_FLASH_ATTENTION=true`.
  gpt-oss:20b / qwen3.5:9b / qwen3.5:4b pulled and resident.
- Codex CLI 0.174.0 verified with local model + tool calling:
  `CODEX_HOME=<minimal> codex exec --oss --local-provider ollama -m gpt-oss:20b`.
  User's desktop `~/.codex/config.toml` has 9 GUI plugins + node_repl MCP that
  inflate the base request to ~273K tokens — production agent MUST use a
  dedicated minimal CODEX_HOME.
- Docker stack `thothcraft-local` live: brain healthy @127.0.0.1:18000,
  CPU llama-server (Qwen2.5-14B) inside brain netns @18881, postgres:16, smoke db.
- adb device `R58M52DJ56E` connected + authorized.
- PipeWire audio up (Ryzen analog mic source, HDMI sink). Bluetooth powered.
- No MQTT broker deployed yet.
- Devices (verified 2026-12-06): Room1 LIVE at `http://10.0.0.23:5000`
  (Thoth Node dashboard; API auth = `Bearer <config.local_token>` — the token
  lives in Room1's own config, is provisioned/generated there, and is also
  exposed via BLE `info["token"]` and the brain_ws channel; see
  `firmware/room-node/thoth/daemon/service.py`, `ipc/client.py`,
  `bluetooth/subsystem.py`). ESP32 excluded this
  iteration. PineTime BLE-connected to phone (10.0.0.230 on GPP1955 WiFi).
  MacBook at `gadmohamed@10.0.0.60` — SSH port open, key auth pending
  user's ssh-copy-id (BLOCKERS B4b).
- gh CLI token INVALID; git+ssh push works (gadm21). No global git identity.

## Inference decision `[bench]` (settles §11 of the iteration brief)

Primary agent/report model: **gpt-oss:20b (MXFP4 MoE)** —
450 t/s prompt / ~13 t/s gen on Vulkan; codex tool-calling verified.
Vision/screen: **qwen3.5:4b** (vision+tools caps; quality unverified).
Interactive low-latency chat: gpt-oss w/ `reasoning_effort=low` (thinking
tokens otherwise push first visible token to ~10 s).
Legacy Qwen2.5-14B is the baseline to retire after replacement passes.
