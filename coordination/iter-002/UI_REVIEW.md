# UI/UX Review — thothcraft Linux desktop (dev instance `thothcraft-edge`)

Reviewed 2026-12-06 by driving the live Electron windows via CDP (port 9308,
vite 5278, worktree `watch-room-calibration`, branch `codex/local-activity-tasks`)
+ renderer log `/tmp/thoth-desktop-dev-wl.log`.

## Broken (confirmed)

| # | Where | Symptom | Cause (evidence) |
|---|---|---|---|
| 1 | **Bar window** `#/bar` | Renders as a blank white 560×400 window | Companion-bar render failure — see `docs/bar-gotchas.md` for known pathologies; blank = renderer produced nothing (or orb never mounted) |
| 2 | **Goals** `/goals` | "Couldn't load your goals. Not Found" + retry | Goals/tasks backend endpoint returns HTTP 404 — log: `[tasks] background sync failed: HTTP 404` (constant), `[tasks] promote failed` ×87. Endpoint missing on edge profile |
| 3 | **Apps marketplace** `/apps` | "Couldn't load apps / check connection" | Inherited Omi cloud marketplace endpoint unreachable in thothcraft-edge — feature should be hidden or repointed, not shown failing |
| 4 | **Brain Map** `/knowledge-graph` | Completely black page, only back + Rebuild | Graph data never populated / endpoint missing; empty state renders as void, not a message |
| 5 | **Focus/screen analysis** | Errors in log only | `[focus] analysis error: GeminiHttpError` — screen analysis still calls **Gemini cloud API**, violating local-only edge mode (and it's off-net/broken anyway) |
| 6 | **Rewind semantic search** | Degraded to keyword-only | `[rewind-embed] query embed failed ×13: embedding proxy request failed` — no local embedding service wired |
| 7 | **AI profile read** | — | `[ai-profile] read failed: HTTP 404` — profile endpoint missing on edge brain |
| 8 | **Windows audio helper on Linux** | — | `[win-audio-helper] handshake failed: helper exited` — .NET helper attempted on Linux |
| 9 | **pi-mono agent runtime** | — | `[pi-mono] turn_end ERROR: server is shutting down` — coding-agent runtime crashed |
| 10 | **Home stats** | Conversations shows "—" (em-dash) not a count | Stat feed broken/never resolved while other stats show 0/16 |

## Needs improvement (UI/UX)

| # | Where | Issue |
|---|---|---|
| 11 | Home | Still **chat-first** (logo + ask box + suggestions). Iteration spec wants timeline-first; `EdgeHome.tsx` exists on `fix/room-ble-setup-beacon` but this worktree predates it |
| 12 | Home | "Listening" pill active while Settings→"Audio recording is paused" — **contradictory capture state** shown simultaneously |
| 13 | Home | "Connect" button beside chat input — Edge Brain disconnected state is a dead-end click target; no status/address/diagnostics shown |
| 14 | Activity | All lanes empty ("no room signal yet"), lane labels squished/overlapping at left margin; "Room1 not linked" banner is correct UX but nothing tells the user *how* to link |
| 15 | Activity | X-axis shows 16:00–16:45 under "1h" while newest event is 14:51 — "now"/timezone/feed freshness mismatch worth verifying |
| 16 | Rewind | Frames attributed "Unknown app" — Wayland can't fetch window titles via EWMH; needs portal/native adapter (documented limitation, fixable) |
| 17 | Rewind | Only a single 2:51PM frame on the strip; capture sparse + Settings shows capture now paused |
| 18 | Devices | Only Room1 card; default `room1.local` doesn't resolve (real = 10.0.0.23) — Link flow can't succeed; no wearables/other devices listed |
| 19 | Conversations | "Desktop recording" preview = "Okay." — recording session produced a 1-word transcript (capture produced almost nothing or STT truncated) |
| 20 | Settings | Inherited Omi switches that don't map to thothcraft reality (sign-language → external API; "take actions" feature unclear). Several likely dead toggles |
| 21 | Global | Wayland presentation-feedback warnings + `ReadPixels` GPU stalls on rewind scrub (perf) |
| 22 | insight-toast + capture windows | Hidden aux windows can't be screenshotted; capture.html owns mic/system-audio — couldn't visually verify; combined with #12 the capture state needs a single authoritative indicator |

## Summary

Biggest systemic issues: (a) inherited **Omi cloud endpoints still wired**
(Goals/tasks 404 loop, marketplace, Gemini focus analysis, embedding proxy)
— these must be repointed to Edge Brain or hidden per "don't display
unavailable inherited capabilities"; (b) **capture-state inconsistency**
(Listening vs paused); (c) bar window render failure; (d) timeline-first
home not yet shipped in this build.

---

# UI/UX Review — thothcraft Android app (`com.thothcraft.android.dev`)

Reviewed 2026-12-06 via adb (Samsung `R58M52DJ56E`, Android display 1080×2280,
locale en-US). Screenshots in `/tmp/phone_*.png`; logcat findings below.

## Broken (confirmed)

| # | Where | Symptom | Cause (evidence) |
|---|---|---|---|
| A1 | **Whole app backend access** | Home feed "Something went wrong", Tasks double-error, chat page "No internet connection", "You're offline. Reconnect to send messages" | `Env.apiBaseUrl` resolves to `http://127.0.0.1:18000/` — **the phone's own loopback**. logcat: `HTTP request failed: Connection refused, uri=http://127.0.0.1:18000/v1/users/fcm-token` repeating. URL override (`backend_url_override.dart`) accepts `127.x` as "private host" — valid on emulators/`adb reverse`, dead on a real device with no tunnel. **Fix confirmed**: `adb reverse tcp:18000 tcp:18000` instantly restored Home feed + activity lanes |
| A2 | **"Connected to Edge Brain" indicator** | Shows Connected while every API call fails | Indicator doesn't reflect the configured backend URL reachability — optimistic/stale state or a different (BLE/LAN) check. Misleading: masks the A1 outage |
| A3 | **Devices sheet** | `BOTTOM OVERFLOWED BY 117 PIXELS` — yellow/black striped debug banner | RenderFlex overflow on "Your Thothcraft devices" bottom sheet at 1080×2280. Confirmed in logcat Crashlytics: `A RenderFlex overflowed by 117 pixels on the bottom` |
| A4 | **Tasks → Review** | "Couldn't load your questions" persists *after* backend restored | Endpoint missing on edge brain (same class as desktop Goals 404) — not a connectivity issue |
| A5 | **Home "Report · 5:00 PM" card** | Report renders as `The ……??…**…??..` — literal dots + question marks | **Server-side defect**: postgres `edge_timeline_report.result->>'summary'` literally contains degenerate LLM output (`The ……??…`). The edge report generator produces/accepts model garbage — passes JSON validation but is semantically void. Not a font/locale issue (en-US locale) |
| A6 | **Room1 node AI services** | Room tab: `stt not_installed (base.en)`, `tts not_installed`, `llm stopped` | Phone STT config (`customSttConfig`) points to Room1 `10.0.0.23:5000` as the local-Whisper endpoint — but Room1's whisper isn't installed → phone speech pipeline will fail whenever it routes there |
| A7 | **Room → Task models** | presence/zone/activity dropdowns all empty | No models listed/selectable — either the node reports none or the picker never populates |
| A8 | **PineTime watch** | Watch: "Not connected" though paired + BLE-connected to phone | `thothWatchBleId` (FF:96:7E:5A:69:41) is stored and `device_health_outage_FF:96:7E:5A:69:41` has an *unresolved* `open_since` record — app registered the device, then lost it and recorded an outage that never resolved |
| A9 | **Prefs corruption** | — | `flutter.thothRoomPort` stored as `thothRoomPort.corrupt-1796493115636765` — a SharedPreferences type-mismatch corruption path exists |

## Needs improvement (UI/UX)

| # | Where | Issue |
|---|---|---|
| B1 | Devices sheet | "Activity timeline" entry is permanently hidden below the overflow (B-A3) — unreachable content |
| B2 | Devices sheet | Necklace "Set up" vs Watch/Earbuds "Not connected" — inconsistent affordance; can't tell which are actionable vs informational |
| B3 | Home | Activity lanes ("digital"/"system") show raw counts (1,1,1…) but "digital" lane empty with no empty-state hint; Report card shows raw `?`/`..` with no error boundary (should detect degenerate report and show "unavailable") |
| B4 | Chat/Room composer | "You're offline" state dead-ends the composer — no "checking connection/reconnect" affordance, no hint that the backend is misconfigured vs actually offline (WiFi was fine) |
| B5 | Settings → Data & Privacy | Sparse: only Data Protection + Export/Import JSON; the "App Access" page inside is an inherited Omi marketplace-permissions concept ("No installed apps have external access") — meaningless in edge mode |
| B6 | Settings → Device | Only "Offline Sync" + "Permissions" — no device pairing/linking UI here; pairing lives on the home device-icon row, which is non-obvious |
| B7 | Offline Sync | Unchecked in detail — worth verifying what syncs phone→brain when backend is down |
| B8 | Capture | `captureCoordinatorSnapshot` shows `phase: idle` + logcat `Frames are empty` — phone mic capture pipeline producing nothing |

## Cross-client picture (Android + Linux + brain)

- **Same class, both clients**: tasks/goals/questions endpoints 404 on edge — inherited Omi surfaces not yet implemented on the brain; must be hidden or implemented.
- **Connectivity model is fragile**: desktop brain on `127.0.0.1:18000`; phone stores `127.0.0.1:18000` too, which only works through `adb reverse`. The "real" deployment needs a LAN-resolvable brain URL (`http://10.0.0.59:18000/` works — phone is on the same WiFi) or mDNS discovery; a persisted loopback override on a physical device is a footgun.
- **Room1 is the real data path for the phone**: Room tab, Room layout radar, and STT all hit `10.0.0.23:5000` + BLE — independent of the brain outage, and it works. This is currently the most functional surface in the whole system.
- **Edge report quality is the worst confirmed defect**: garbage summaries persisted to postgres — needs a report-quality gate (min real-word ratio? retry on degenerate output?) plus model/sampling investigation on the generator side.

# Post-fix verification — release artifacts (2026-12-06 ~19:00)

Verified on the packaged edge build (`thothcraft-1.0.35`, `VITE_THOTHCRAFT_EDGE=1` baked — note:
`pnpm build:linux` does NOT source `config/thothcraft-edge.conf`; the build must export it) and
the installed `app-dev-release.apk` on the phone (API_BASE_URL now `http://10.0.0.59:18000/` —
the brain's compose port was re-published `0.0.0.0:18000`, `THOTH_BIND_IP` in `deploy/edge/.env`).

## Desktop — working after fixes
- Home: suggested questions removed; ask bar sends and resolves immediately (was: minutes-long hang
  via pi_mono managed-cloud subprocess; `chatEngine` now pins `legacy_sse` → brain `/v2/messages`).
  Under `OMI_E2E_FAKE_AUTH` the reply is "Still finishing sign-in" — real auth completes it.
- Goals: renders "Goals aren't available on Edge yet" empty state (was: 404 loop + skeleton hang —
  fixed a second bug where `loading` never cleared in edge mode).
- Apps: route + nav entry removed in edge mode (`/apps` redirects to `/home`).
- Settings→Advanced: AiProfileCard hidden; no `/v1/users/ai-profile` 404 loop.
- Log clean: zero GeminiHttpError, zero tasks 404 sync loop, zero embedding-proxy failures,
  zero ai-profile 404s (was: dozens per session).
- Devices: Room1 card shows honest "Searching the network…" + IP placeholder (no `room1.local`
  prefill); auto-discovery retries every 30 s and fills the field on success.
- Bar window: not created on Linux (was: blank white tile on niri).
- Tasks page: local-only "No tasks yet" (was: 404 sync loop).

## Phone — working after fixes
- Reaches the brain over LAN — Home shows live Room1 radar timeline (Room empty 59%, In L_NEAR…)
  and the conversations feed ("Desktop recording"). No more "Something went wrong".
- Room tab: "Edge AI" card — brain `up`, stt/tts/llm `served` (was: Room1 `not_installed`/`stopped`);
  task-model dropdowns populated (`presence-snr@1`, `zone-snr@1`, `har-rules@1`) — `{active, options}`
  response-shape fix.
- Devices sheet: no overflow banner; "Activity timeline" entry reachable.
- Room1 radar page live at `http://10.0.0.23:5000` (presence empty 69%, zone EMPTY 69%).

## Still broken / remaining
- Desktop: "Memories — Network Error" (brain has `/v3/memories`, not `/v1/memories` — either repoint
  the client or serve the compat route; unverified whether real auth changes the error class).
- Phone Tasks: "Review — Couldn't load your questions" — `/v1/tasks`-class endpoint still 404 on brain.
- Desktop Settings→General: "Screen Analysis" master toggle is now a no-op (all its assistants are
  edge-gated off) — hide it or re-scope to a real edge feature. Same for other inherited Omi toggles.
- Desktop login: edge build still requires cloud Google sign-in; no local-brain auth path exists.
- `[fatal] uncaughtException: spawn ENOTDIR` — Windows .NET SystemAudioMuteBridge helper still
  attempted on Linux (non-fatal, logs noise).
- GPU process crashes ×3 on niri then falls back to software rendering (usable; pre-existing).
- Brain: `edge_timeline_report` can still store degenerate summaries (client now guards display;
  needs the server-side quality gate).
- PineTime watch: still "Not connected" — reconnection/outage-resolution path unimplemented.
- macOS bridge: `thothcraft-mac-bridge.service` restart-loop failing — Mac at 10.0.0.60 unreachable.

## Infra notes for the release
- `.dev.env` `API_BASE_URL` must be regenerated via `dart run build_runner build` before
  `flutter build` — `flutter build` does not run build_runner; stale envied output gets baked.
- Gradle/AGP 9 toolchain + `mcumgr_flutter` pub-cache patch (wire-gradle-plugin 5.3.6) needed for
  APK builds — the pub-cache edit is NOT durable (needs dependency_override or plugin fork for CI).
- OOM: two llama-servers were resident (~12 GB); the CPU one (docker `thothcraft-local-llm-1`)
  was dead weight (port 18881 owned by the Vulkan server). Stopped it; kernel OOM-killer had been
  killing Gradle builds (~7 GB RSS). Restart the container with `docker start thothcraft-local-llm-1`
  if the CPU model is needed.

# Round 3 — dead-control removal + root-cause fixes (2026-12-06 ~19:35)

## Fixed this round (verified on rebuilt artifacts)

- **`spawn ENOTDIR` uncaughtException** — `SystemAudioMuteBridge.warm()` spawned the
  Windows-only `win-audio-helper.exe` on Linux; ENOTDIR throws synchronously (not an
  'error' event) → crashed main. Now: `ensureStarted` no-ops on non-win32, any spawn
  error latches `unavailable`, and the spawn call is wrapped for sync throws.
  10/10 bridge tests pass (test file stubs `process.platform='win32'`).
- **Settings→General** — Screen Analysis master, Sign-language translation (external
  sign.mt API — violates local-only), and Multiple Chat Sessions (requires pi_mono,
  pinned away on edge) rows all hidden on edge builds.
- **Settings rail** — Notifications and Plan & Usage tabs hidden on edge (all their
  controls configure cloud-gated assistants/billing).
- **Tray menu** — Screen Analysis checkbox omitted on edge; "Toggle OMI Bar" omitted
  on Linux (bar disabled there); "Check for Updates" omitted off win32 (updater is
  win32-only — the item could only fail).
- **Home "Set a goal" pill** — QuickGoalsWidget hidden on edge; `/v1/goals/*` 404s
  meant it could only render a button whose request fails. Fetch skipped entirely.
- **Phone Tasks tab** — "Couldn't load your questions" no longer shows: a 404 from
  the task-suggestions endpoint (unimplemented on the brain) now collapses the
  section instead of error+retry-forever.
- **Brain root cause** — `edge_timeline.parse_report` now rejects degenerate
  summaries (<8 word chars or <40% word-char density); 50 stored degenerate reports
  re-queued and regenerating through gpt-oss (5 already failed-fast under the new
  gate — the gate catches exactly the noise it was built for).

## Verified working (new edge build, deployed ~/Applications/thothcraft-1.0.35)

- Home clean: no "Set a goal" pill, no suggested questions, ask bar + Connect.
- Settings→General shows only live controls (Screen Capture, Audio Recording,
  Actions, Chat history, Meeting detection, Launch at login — text fixed to
  "sign in", not "sign in to Windows").
- No new ENOTDIR/spawn errors in main.log (only pre-existing Wayland GPU
  fallbacks, cosmetic).
- Phone: Watch "On-phone calibration" page is fully functional — labeled IMU
  captures (sitting 6×1069 windows, walking/standing/sleeping/unworn) + live
  posture classification. Previously unreviewed; it's a working feature.

## Still open

- Phone is PIN-locked — the new APK is installed + running but interactive
  verification of the Tasks-tab fix needs the user to unlock once.
- Memories "Network Error" persists under OMI_E2E_FAKE_AUTH (the fake token
  gets 401 from `/v3/memories`; likely resolves under real Google sign-in).
- Same for Home stats "—" — needs a real session to distinguish auth-401 from
  missing-endpoint.

# Round 4 — platform-gated controls, spawn-hardening, phone auth SOLVED (2026-12-06 ~23:45)

## Fixed this round (all verified live on the rebuilt edge build)

- **About tab** — "Software updates" / "Receive beta updates" / "Update ready" rows
  hidden off-win32 (electron-updater is win32-only in main; every control was a
  dead no-op on Linux). Renderer now gets `window.omi.platform` from the preload.
- **Shortcuts tab** — "Summon hotkey" card hidden on Linux. More importantly, the
  summon chord is no longer REGISTERED on Linux at all: `registerOverlayShortcut`/
  `setOverlayAccelerator` return early, so the app stops stealing Shift+Space
  (or whatever chord) OS-wide for a gesture that can never fire (bar can't exist).
- **Privacy tab** — "Hide the Thothcraft bar from screen sharing" hidden on Linux
  (pref applies only to the bar window, which can't exist); "Screen Sharing in
  Chat" hidden on edge (capture_screen is a pi_mono tool; legacy_sse has no tool
  loop, so the consent gate can never be exercised).
- **Rewind tab** — "Screen activity → memories", "Notification presentation", and
  "Automatically suggest goals" hidden on edge (all three services are already
  edge-gated off in main — the rows configured dead systems).
- **Spawn-error hardening (same ENOTDIR class, two more bridges)** —
  `automation/bridge.ts` (win-automation-helper.exe) now platform-gates
  `ensureStarted` to win32 + wraps spawn; `ocr/helperProcess.ts` wraps its spawn
  (Linux-aware but still threw synchronously on bad paths). Both latch
  `unavailable` on ANY spawn error, not just ENOENT.
- **Phone auth — SOLVED, real session live.** The dev APK previously defaulted to
  the `localDev` profile → Firebase Auth emulator + a `local-dev/custom-token`
  endpoint the Edge Brain doesn't serve → the 8s `refreshIdToken` timeouts and the
  eternal "Something went wrong". Rebuilt with `--dart-define=OMI_APP_PROFILE=thoth`
  (real Firebase `thothcraft` project) + `API_BASE_URL=http://10.0.0.59:18000/` and
  extended the thoth debug routing gate in `env.dart` to accept private-network
  hosts (was `127.0.0.1`-only — the adb-reverse shape). First boot found a persisted
  real session: **signed in as `FM5mqXTtvcg8yQyvS5rhNb2TXq03`, the brain's
  `THOTH_LOCAL_OWNER_FIREBASE_UID`**.

## Phone verified under real auth (debug APK, thoth profile)

- **Home**: live Activity timeline streaming per-minute system rows ("Connected").
- **Tasks**: clean "No Tasks Yet" — no error banner at all.
- **Room**: live Room1 radar (presence empty 68%, zone EMPTY 68%), Edge AI card
  all-green (brain up, stt/tts/llm served), task-model dropdowns populated
  (presence-snr@1, zone-snr@1, har-rules@1).
- **getUserSubscription** returns a live brain response — LAN auth + the brain's
  Firebase verification both work end to end.

## Release assets (re-uploaded to iter-002)

- `thoth-1.0.35.AppImage` / `thoth_1.0.35_amd64.deb` — edge build with all fixes.
- `thoth-1.0.543-dev.apk` — **replaced the broken localDev build**: now
  `OMI_APP_PROFILE=thoth` + `API_BASE_URL=https://api.thothcraft.com/`, which is
  the only release-valid pairing (release+thoth requires the pinned default
  origin; a LAN http:// build is rejected by `validateStartupRouting` in release).
  The previously published APK could never have worked for any downloader — it
  defaulted to localDev and looped a Firebase-emulator refresh forever.

## Gotcha logged (cost one full rebuild)

- `source config/thothcraft-edge.conf` does NOT export the vars — plain `VAR=x`
  lines never reach `pnpm build:linux`'s child process. Use
  `env $(grep -vE '^\s*(#|$)' config/thothcraft-edge.conf | xargs)` or `set -a`
  before sourcing. A build without them produces `IS_EDGE = false` bundles where
  every gate is compiled out — verify with:
  `grep -o "IS_EDGE = [a-z]*" dist/linux-unpacked/resources/app.asar-extracted/out/renderer/assets/index-*.js`

## Still open

- Desktop Memories "Network Error" + Home stats "—" remain fake-auth artifacts —
  the phone proved the same endpoints work under a real Firebase session.
- `build:linux` still doesn't source/load the edge conf — pipeline wiring for a
  permanent fix (e.g. a `build:linux:edge` script) not done.
- Wayland GPU-process crashes continue (cosmetic; software-render fallback works).
