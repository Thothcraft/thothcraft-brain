# Personal Thoth on Edge Brain

Deploy Brain first, then the clients. This runtime is activated by the existing
`server.edge:app` lifespan and waits for the configured local owner to enroll.
Use a single Uvicorn worker and persist the runtime directory. It holds an
owner-specific SQLite WAL ledger under a process lock. Keep its backups private.

| Setting | Purpose |
| --- | --- |
| THOTH_STATE_DIR | Persistent writable directory (default /data/thoth) |
| THOTH_CHAT_URL | Local OpenAI-compatible base URL, including /v1 |
| THOTH_CHAT_MODEL | Lightweight model ID (default qwen3:4b) |
| THOTH_REASON_URL | Local OpenAI-compatible base URL, including /v1 |
| THOTH_REASON_MODEL | Reasoning model ID (default gpt-oss:20b) |
| THOTH_INTERVAL_SECONDS | Periodic cognition cadence (default 600, minimum 60) |
| THOTH_WHISPER_MODEL | Existing local faster-whisper model directory |

The configured model servers must actually serve these IDs. URLs default to
THOTH_LOCAL_LLM_URL if set; use distinct endpoints if needed. No hosted model
fallback. Link-local, public and arbitrary DNS destinations are rejected.
The existing context map pipeline runs with a local inference injection; its
output and bounded recent observations feed versioned working context. Model
configuration, persona, revisions, shared turns, and run records live on the
Brain. The cognition loop reads recent owner observations and supported app
documents; direct filesystem content requires authorized ingestion. Files and
interests are local evidence searches; the embeddings worker performs offline
lexical feature hashing, not semantic neural embeddings. Vision input may be
submitted as authorized text observations (no new VLM worker).

## API
All endpoints are under /v1/thoth. Owner identity is required. Use scoped
automation credentials for dedicated clients: thoth:read for state/events,
thoth:chat for turns/interrupt/audio, thoth:observe for explicit evidence,
thoth:delegate for background tasks. Persona PUT requires a full owner session.
Dedicated Thoth-only keys cannot use unrelated legacy endpoints.

* GET state, interests, runs
* PUT persona (full document; edit through Electron settings)
* POST turns with stable turn_id, text, source, thread_id=main and optional context
* GET events?after=0&turn_id=... (SSE; poll=true for JSON). SSE event IDs
  are monotonically increasing. Save the last consumed sequence, not the
  server's latest sequence if a paginated batch was only partly consumed.
* POST interrupt with a specific turn_id
* POST runs with plugin, prompt, source and run_id (explicit user delegation)
* POST observations: id, source, kind, content, significant
* POST voice/session creates a short-lived one-use ticket. Open /voice/stream
  as a WebSocket and send the ticket as the first JSON frame. After ready,
  send binary 16kHz mono signed little-endian PCM frames (≤65536 bytes).
  JSON commit finalizes the buffer; interrupt stops synthesis and generation.
  Audio frames are base64 WAV segments, with partial and final transcripts,
  turn.delta and turn.done sharing the same durable turn sequence.
  Conversational audio is kept in RAM, not the capture store.
* POST voice/transcribe accepts bounded WAV; POST voice/synthesize accepts
  text JSON and returns a WAV using the persona voice.

Existing /v2/messages main history, sends, and clear operations adapt to the
same owner thread. Named sessions remain separate. Older main-thread history
is migrated once. Chat history and permission-controlled derived memory are
distinct; disabling memory writes does not erase conversation history or old
revisions. Clear conversation from an owner session to remove the transcript.
Use authenticated TLS or the owner's trusted local network. Do not publish
the WebSocket or inference server directly to the public internet.

Scheduler defaults to no autonomous actions. Enable only chosen read-only
workers through persona; coding and device execution remain explicit requests.
Coding reuses the existing local task execution pipeline. Interrupted work
is marked interrupted on recovery, not automatically retried. The current
code does not add new remote-control permissions, internet crawling, push
infrastructure, or general-purpose autonomous execution. Desktop notification
routing depends on client visibility and OS notification permission.

Run `pytest tests/test_thoth_runtime.py` with pytest-asyncio installed.
The tests use deterministic fake inference, not real hardware/models.
