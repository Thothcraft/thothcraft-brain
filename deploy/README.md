# Deploy profiles

`thothcraft-brain` ships two deployment profiles from one codebase:

| Profile | Where | Scope |
|---|---|---|
| `cloud/` | Railway | Google-only auth, accounts, subscriptions, device registry, off-LAN relay (edge↔apps WSS tunnel), thin Postgres |
| `edge/` | mini PC (Docker Compose) | Everything with data gravity: Postgres+pgvector, MQTT, LLM (LiteLLM→Ollama/Anthropic), faster-whisper, Piper, occupancy fusion, files/vault, ntfy, Home Assistant, Playwright, SearXNG, hosted web apps |

Profile selection is env-driven (`BRAIN_PROFILE=cloud|edge`); routers/services
gate on it. The cloud profile must stay thin — no user media, no inference.

`edge/` ships the mini-PC compose stack (see `edge/README.md`); `cloud/`
carries the Railway env diff + service config reference.
