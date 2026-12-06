# Deploy profiles

`thothcraft-brain` ships two deployment profiles from one codebase:

| Profile | Where | Scope |
|---|---|---|
| `cloud/` | Railway | Google-only auth, accounts, subscriptions, device registry, off-LAN relay (edge↔apps WSS tunnel), thin Postgres |
| [`edge/`](edge/README.md) | mini PC (Docker Compose) | Local API, Postgres, llama.cpp, faster-whisper, eSpeak NG, desktop capture, and fleet records |

Profile selection is env-driven (`BRAIN_PROFILE=cloud|edge`); routers/services
gate on it. The cloud profile must stay thin — no user media, no inference.

The edge Compose project and Railway configuration can be deployed independently.
