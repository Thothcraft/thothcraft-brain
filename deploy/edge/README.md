# Local Brain

This Compose project runs Brain, PostgreSQL, and llama.cpp on one Linux x86-64 host.
Brain also runs faster-whisper on CPU and uses eSpeak NG for speech synthesis.
Local sessions, activity, conversation transcripts, and fleet state share the
existing Brain APIs. PostgreSQL and the model server have no published ports.
The Railway deployment configuration is independent of this project.

## Start

From this directory, copy `.env.example` to `.env`. Generate separate values
with `openssl rand -hex 32` for the database password and signing key. Keep
the same database password for the lifetime of the volume. Set
`FIREBASE_PROJECT_ID` to the Thothcraft Android `thoth` profile Firebase project ID (`thothcraft`) and
`THOTH_LOCAL_OWNER_FIREBASE_UID` to the Firebase UID of the local owner.
Brain matches the owner only after verifying the Firebase ID token.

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

An isolated development stack can use `THOTH_EDGE_ACCESS_KEY` and
`POST /v1/edge/session` with Firebase disabled. This mode is intended for
local API smoke tests; the desktop sign-in screen uses Google.

## Local data

- The `database` volume holds fleet records, timeline events, chat, and
  transcription results.
- The `data` volume holds explicitly saved screenshots under `captures/<user-id>`. The screenshot OCR endpoint extracts text with local Tesseract and does not store the supplied image.
- The models directory is mounted read-only and is independent of the volumes.
- ActivityWatch and Kismet run on the host or another trusted collector. Set
  their URLs to addresses reachable by the Brain container. A collector bound
  solely to host loopback is unreachable via the default Docker host gateway.
