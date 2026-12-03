# Cloud deploy — Railway (`api.thothcraft.com`)

The cloud profile is the thin edge of one codebase: Google-only OAuth,
accounts/profile, billing, privacy, edge registry (`/v1/edge/*`), JWKS,
the off-LAN relay (`/v1/relay/*` + `WS /edge/tunnel`). It mounts **no**
media/inference/files/context routers and provisions only `CLOUD_TABLES`.

## Env diff vs the live v1.0.0 monolith

Apply **only after the edge brain is verified live** (operator action):

| Var | Change |
|---|---|
| `BRAIN_PROFILE` | **set `cloud`** — the only functional flip |
| `JWT_PRIVATE_KEY_PEM` | **set** — RS256 private key for issued tokens; JWKS at `/v1/auth/jwks.json` serves the public half. Keep the same `SECRET_KEY` so live HS256 tokens verify during their TTL (dual-verify window). |
| `DATABASE_URL` | unchanged — `postgres.railway.internal` db `thothcraft` |
| `DB_SSLMODE` | `disable` (Railway private networking) |
| `SUPABASE_*` | **do not delete** — storage still live (D4); removal lands with the edge files service |

## Builder config

`railway.json` in this directory is the reference service config — the
live service builds the root `Dockerfile` via nixpacks and starts
`python run.py` (`Procfile`). Health check: `GET /health` →
`{"ok": true, "profile": "cloud"}`.

## Invariants

- Google-only OAuth (`/v1/auth/*`); password routes stay 410.
- Cloud DB never grows edge tables (`tables_for_profile("cloud")`).
- Relay requires a live edge tunnel for the token's owner; 503
  `{"detail":"edge offline"}`, 504 after `RELAY_TIMEOUT_S`.
- One tunnel per user (newest wins); v2 stream frames ride the same socket.
