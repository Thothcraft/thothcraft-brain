# Edge Brain latency benchmarks

Run on the **actual Ubuntu Edge Brain**, not a cloud runner. All measurements use `time.perf_counter_ns()` and emit individual JSON lines plus a report with P50, nearest-rank P95 and failures. Use three repeats for a smoke run, at least 20–30 for a useful P95. Keep other tasks idle for baseline; separately run overlap tests. No models are downloaded and no cloud inference is used.

## 1. Host-side inference

From the repository root:

```bash
git pull --ff-only
python3 benchmarks/edge_latency.py \
  --reason-url http://127.0.0.1:18881/v1 --reason-model gpt-oss:20b \
  --prompts 512 4096 16384 --outputs 64 256 --repeats 3 \
  --out reason-latency.json
```

To get model loading and exact Ollama token counts/durations (only if Ollama is installed and the models are already present):

```bash
ollama list
python3 benchmarks/edge_latency.py \
  --ollama-model gpt-oss:20b --ollama-model qwen3:4b \
  --cold --prompts 512 4096 --outputs 128 --repeats 3 \
  --out ollama-latency.json
```

Replace the small model tag with the actual installed tag. **Cold mode explicitly unloads the named models**; it must not be run while they are serving real work. Do not load Ollama alongside the production Vulkan server unless sufficient shared RAM is available. Warm runs use a consistent requested context size and a new prompt prefix to limit cache reuse. The requested prompt size is approximate: use the server's evaluated token count where available. GPT-OSS may spend some or all of the output budget on reasoning. Report first generated content and first visible text separately; a missing visible timestamp means no visible text was received.

Native servers are normally resident; measuring their actual process load requires an explicit restart. The following optional, disruptive command times stop/start-to-health for the production Vulkan service and/or Compose chat-llm service; run only during a maintenance window:

```bash
python3 benchmarks/edge_latency.py --restart-native vulkan --restart-native chat \
  --repeats 3 --out startup-latency.json
```

This measures process/model readiness, not cold OS page cache or machine boot. Native first/repeated request tags are not claims of cold/warm residency. Model loading on Ollama is reported separately from prompt evaluation and generation.

## 2. Production memory, voice and both local model servers

The deployed Brain image installs faster-whisper, FFmpeg, eSpeak NG, Tesseract and the server dependencies. Its chat model is inside the Brain network namespace and may only be reachable from there. Copy the script into the running container; no rebuild is required.

```bash
cd deploy/edge
docker compose cp ../../benchmarks/edge_latency.py brain:/tmp/edge_latency.py
docker compose exec -T brain sh -c '
  PYTHONPATH=/app python /tmp/edge_latency.py --store --media \
      --records 10000 --repeats 5 --out /tmp/storage-media-latency.json
'
docker compose cp brain:/tmp/storage-media-latency.json ../../storage-media-latency.json

docker compose exec -T brain sh -c '
  PYTHONPATH=/app python /tmp/edge_latency.py \
      --chat-url "$THOTH_CHAT_URL" --chat-model "$THOTH_CHAT_MODEL" \
      --reason-url "$THOTH_REASON_URL" --reason-model "$THOTH_REASON_MODEL" \
      --prompts 512 4096 --outputs 64 256 --repeats 3 --concurrent \
      --out /tmp/combined-model-latency.json
'
docker compose cp brain:/tmp/combined-model-latency.json ../../combined-model-latency.json
cd ../..
```

The small chat model has a configurable context budget (default 8192): do not use a 16K input with an 8K model. Run a separate large-model-only prompt sweep for larger contexts. `--concurrent` compares overlapping small/large requests with the isolated samples. The isolated memory suite uses the real SQLite Store, event ledger and lexical embedding worker with a temporary synthetic database; no owner memory changes. The real OCR and ASR/TTS functions require the deployed binaries/models. ASR uses synthetic speech by default; pass `--audio /path/to/representative.wav` for a real, consented fixture (only processed locally). Repeated clips may not represent spontaneous noisy speech. The script records produced audio duration and ASR real-time factor (processing seconds / input seconds). It does not measure word error rate or audible playback latency.

## 3. Live runtime (explicit opt-in)

Provide an existing owner access JWT via the environment, or a scoped Thoth automation key via `THOTH_BENCH_API_KEY` with appropriate read/chat/delegate scopes. Never put credentials in the command line, the report or Git. Browser jobs require an owner credential authorized for the legacy browser endpoint. Adjust port if the Edge deployment uses a nondefault port.

```bash
read -rs -p "Owner access token: " THOTH_BENCH_TOKEN; echo
export THOTH_BENCH_TOKEN
python3 benchmarks/edge_latency.py \
  --api-url http://127.0.0.1:18000 --api-voice --live-chat \
  --repeats 3 --out runtime-latency.json

# Optional WebSocket full voice turn; requires ffmpeg and websockets on host.
python3 benchmarks/edge_latency.py \
  --api-url http://127.0.0.1:18000 --live-voice \
  --repeats 3 --out voice-turn-latency.json

# Observe the normal periodic cognition cycle without triggering one.
# Wall elapsed includes time waiting for the next cycle; server_cycle_to_save_s
# is the measured active cycle time. Avoid chat/tasks while observing.
python3 benchmarks/edge_latency.py \
  --api-url http://127.0.0.1:18000 --observe-cognition \
  --timeout 1200 --repeats 3 --out cognition-latency.json

# Agent-driven file modification, independent verification, approval-gate timing.
# Host only; requires the configured local agent and git.
python3 benchmarks/edge_latency.py \
  --api-url http://127.0.0.1:18000 --live-task --repeats 1 \
  --timeout 900 --out task-latency.json

# Chrome extension must be connected and polling. Only navigate/read the test page.
python3 benchmarks/edge_latency.py \
  --api-url http://127.0.0.1:18000 \
  --browser-url https://example.com --browser-expect "Example Domain" \
  --repeats 3 --out browser-latency.json
unset THOTH_BENCH_TOKEN THOTH_BENCH_API_KEY
```

Live chat and full voice tests create synthetic turns in the owner's persistent conversation. The task suite creates fresh disposable git repos under `~/Thothcraft/bench-fixtures` and task records, edits only a synthetic fixture, independently verifies its contents and the task test step, and stops the benchmark at the approval gate. Nothing is auto-approved or uploaded. Run when no actual agent tasks are active. The fixture remains for inspection. A failed or timed-out browser job may remain in the browser queue; do not run unless the extension is online. Browser results measure navigation/extraction, not arbitrary GUI interaction. Full voice measures first WAV arrival, not speaker playback.

## 4. Interpret the report

Each row includes elapsed seconds, operation, status, relevant prompt/output configuration, model token counts/timings when provided, first-token/first-visible timestamps, available system RAM before/after, or runtime server event timestamps where applicable. Available RAM is a system-wide snapshot, not process peak memory. The Radeon 780M uses shared memory; Ollama residency reports allocation rather than dedicated GPU VRAM. A task's `to_review_s` excludes cleanup; its step timings use server event timestamps. Browser and graph completion detection can add up to one poll interval (~250 ms), plus request latency. Cognition wait includes the time until the next scheduled cycle; use server cycle timing instead.

Compare P95 (not average) for each workload. Separate queue, load, prefill, hidden reasoning, visible generation, tool execution, verification and user-approval wait. Use at least 20 repeated samples for scheduling and a concurrent run to identify contention. Failed samples are counted separately and excluded from latency percentiles, not converted to zero.

Offline harness tests:

```bash
python3 -m unittest discover -s tests -p test_edge_latency_benchmark.py
```

The script exits nonzero when any operation errors but still emits its report. Live model, voice, Chrome, and agent measurements require the actual deployed services. No timings from the test runner should be treated as Edge Brain results.
