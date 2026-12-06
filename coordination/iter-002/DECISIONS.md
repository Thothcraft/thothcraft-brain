# DECISIONS — iter-002

| # | Decision | Rationale / evidence | Status |
|---|---|---|---|
| D1 | Primary local model = gpt-oss:20b MXFP4 | 4× faster than 14B baseline (450 pp / 13 tg t/s Vulkan); codex tool-calling verified | decided [bench] |
| D2 | GPU path = llama.cpp Vulkan / Ollama+Vulkan iGPU | ROCm needs sudo install + gfx1103 support uncertain; Vulkan verified working | decided [live] |
| D3 | Production agent = codex exec/app-server on ollama `--oss` provider, dedicated minimal CODEX_HOME | Verified E2E incl. tool calls (3291-token base); user's GUI config would send 273K-token requests | decided [live] |
| D4 | Vision model = qwen3.5:4b | vision+tools capabilities, 3.3 GB, 262K ctx | tentative — verify vision quality |
| D5 | Screen/window capture must use PipeWire/xdg-desktop-portal | Session is Wayland; EWMH only sees XWayland | decided [live] |
