# BLOCKERS — iter-002 (known at handoff)

| # | Blocker | Action needed | Owner |
|---|---|---|---|
| B1 | Missing apt pkgs: curl(?) build-essential cmake ninja-build pkg-config ffmpeg libvulkan-dev android-tools-adb | `sudo apt install -y ...` — needed for native builds; Vulkan prebuilt binaries already work without them | user |
| B2 | `gh` token invalid | `gh auth login -h github.com` if PRs should be created via CLI | user |
| B3 | No global git user.name/user.email | set identity or use per-commit `-c` flags | user/agent |
| B4 | ~~Room1 unreachable~~ RESOLVED: Room1 live at http://10.0.0.23:5000 (Thoth Node dashboard; API needs auth token — see local_api/). No MQTT broker on Edge Brain yet — Room1→brain ingestion path still to be built. PineTime BLE→phone. ESP32 skipped this iteration | Build Room1→Edge Brain ingestion (MQTT broker + publisher path per docs/mqtt-topics.md) | agent |
| B4b | MacBook SSH auth not configured — gadmohamed@10.0.0.60 reachable, key rejected | user runs `ssh-copy-id gadmohamed@10.0.0.60` once (or adds gad-c's pubkey to Mac's authorized_keys) | user |
| B5 | apps repo has 8 unpushed commits + modified firmware files on `fix/room-ble-setup-beacon` | do not overwrite; decide whether to push | user/agent |
| B6 | Swap ~6 GiB in use; keep memory headroom when loading models | monitor `free -h` | agent |
| B7 | Production cloud/Railway migrations | explicit user approval gate | user |
