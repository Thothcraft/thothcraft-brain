# Handoff — Agent 2 (backend) progress

**Status: PARTIAL** — whispy contract + omi-compat core + edge runtime
landed on `agent/iter-001-backend`; IoT sense-node work and final lane
sweep pending.

## Exact refs

- Brain: worktree `team/wt-omi-absorb`, branch `agent/iter-001-backend`.
- Whispy: worktree `team/wt-whispy-contract`, branch
  `agent/whispy-mqtt-contract`, commit `5d39180`.
- IoT: branch `agent/iot-sense-node` planned (not started).

## Landed

| Commit | Scope |
|---|---|
| `6ec91704` | `create_app(profile)`, RS256+JWKS dual-verify, edge registry + tunnel v1/v2 relay, capabilities + 501 matrix, lazy OpenAI |
| `a71bbf8e` | `server/omi_port/` (deterministic minimum + ported Omi prompts w/ MIT notice @ apps `b08597dd`), `/v1/conversations/from-segments`, `/v1/review/changes` +undo/redo, SSE `/v2/messages`, `/v2/chat-sessions`, stdout→stderr logging (N1) |
| `72ffa47a` | `server/edge/` mqtt_ingest + tunnel_client + mdns, lifespan wiring, `deploy/edge` compose stack + README, `deploy/cloud` Railway refs, `docs/api-edge.md`, deps (paho-mqtt, websockets, zeroconf) |
| `5d39180` (whispy) | vendored mqtt-envelope schema + 7 subject fixtures, `test_mqtt_envelope.py`, v0.1.1 |

## Acceptance state (local `run.sh` lanes)

- brain: **27 pass / 3 skip** (F1 manual MA-7, F6+MS live/env-blocked)
- omi: F1/F2/F4/F11 + N1 static pass; F3 blocked `OMI_LISTEN_WAV`;
  F7–F10 tracked (non-blocking)
- whispy: WSP-F1a 9 tests pass; whispy suite 159
- brain repo suite: **221 pass / 5 fail** — identical to baseline K1/K2
  (`test_automation`, `test_context_builder` ×4)

## Env notes

- Brain `requirements.txt` now includes `httpx`, `paho-mqtt`,
  `websockets`, `zeroconf` — the earlier httpx import failures were the
  missing-dep env gap (K1-class), now closed.
- Suite invocation: `PYTHONPATH=$PWD uv run --python 3.12
  --with-requirements requirements.txt --with-requirements
  coordination/iter-001/acceptance/requirements.txt --with pytest
  pytest tests/ -q`
- Acceptance results artifacts gitignored (`acceptance/results/`).

## Remaining

- IoT repo: `edge_bus`/`edge_client`/cmd handler/`thoth pair`/sense
  profile per `thothcraft-iot/docs/agent-plan.md` (acceptance lane is
  live-env-blocked by design).
- `compose.yaml` image tags are best-known current; record digests into
  `release-candidate.json` when cut (MA-*).
- mDNS inside compose advertises the container IP unless brain runs
  host-networked or an avahi reflector exists — documented in
  `deploy/edge/README.md` §discovery.
