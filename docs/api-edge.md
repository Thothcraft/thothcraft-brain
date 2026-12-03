# Edge integration contract (iter-001)

The stable surface the IoT/Whispy/Apps agents code against. Schema owners:
`coordination/iter-001/contracts/`. All JSON.

## Auth

| Item | Contract |
|---|---|
| User JWT | RS256, header `kid`; claims `sub` (user id str), `email`, `role`, `plan`, `iat`, `exp`. Legacy HS256 accepted until expiry (dual verify, D2). |
| JWKS | `GET /v1/auth/jwks.json` → `{"keys":[{kty,n,e,kid,alg:"RS256",use:"sig"}]}`. Edge verifies offline; no fresh login presumed while disconnected. |
| Node token | `POST /v1/edge/register` (Bearer user JWT) `{"kind":"edge"\|"node","name","hostname"}` → `{"node_id","token","mqtt":{"username":node_id,"password":token}}`. HMAC/RS256 scoped token; verify via the same decode path. |

## Edge registry + relay

| Route | Behavior |
|---|---|
| `GET /v1/edge/nodes` | `[{node_id,kind,name,hostname,last_seen_at,online}]` for the bearer user. |
| `WS /edge/tunnel?token=<edge token>&v=2` | Edge-initiated, `kind=="edge"` only. Newest connection wins. v1 frames `{id,method,path,headers,body_b64}` → `{id,status,headers,body_b64}`; v2 adds `stream_open|accept|data|credit|close` (tunnel-frame.v2 schema). Edge sends `{"type":"ping"}` every 20 s. |
| `ANY /v1/relay/{path}` | Bearer user JWT → forwarded over that user's live tunnel; 503 `edge offline`, 504 after `RELAY_TIMEOUT_S` (30 s default). |
| `GET /v1/edge/capabilities` | Route-family matrix state (`native|degraded|relay_only|not_supported`), profile, provider names. D16. |
| `GET /health` | `{"ok":true,"profile","version"}` — also the edge discovery probe. |

## Discovery + ingest

| Item | Contract |
|---|---|
| mDNS | `_thoth-edge._tcp` port 8080 on `BRAIN_PROFILE=edge` + `EDGE_MDNS=1`. |
| MQTT | `thoth/<node_id>/<subject>`; envelope `{v:1,ts,node_id,subject,data}` (mqtt-envelope schema). Valid envelopes land as context evidence keyed on the node's owner; `external_id = node:subject:ts` dedupes backfill/redelivery. Unregistered nodes dropped. `state` LWT stays a plain string, intentionally outside the envelope. |

## Omi compat (edge profile)

Families per `contracts/omi-compat/route-matrix.yaml`; anything mounted but
not yet ported answers 501 `{"code":"not_supported"}` — never a pretend
200. Implemented this iteration: `/v1/users*`, `/v2/users`-adjacent
profile/flags/home subsets, `/v1/conversations` (+`from-segments`),
`/v3/memories`, `/v1/action-items`, `/v1/review/changes` (+undo/redo),
`/v2/messages` (SSE `data:` deltas + `done:` base64 ServerMessage),
`/v2/chat-sessions`, `/v2/sync-local-files`, `/v2/files/endpoints`,
`/v1/integrations*`, `/v1/activity`.

Memory writes are never silent: extraction emits typed changes
(`add|update|remove|no-op` + provenance + undo state) on
`/v1/review/changes` — `app_doc` remains the single authority (D6).
