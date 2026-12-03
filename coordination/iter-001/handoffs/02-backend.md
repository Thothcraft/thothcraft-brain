# Handoff — Agent 2 (backend) progress

**Status: SUBSTANTIAL** — whispy contract, omi-compat core, edge
runtime + deploy stack, and the IoT sense-node lane all landed; final
GREEN evidence sweep remains.

## Exact refs

- Brain: worktree `team/wt-omi-absorb`, branch `agent/iter-001-backend`.
- Whispy: worktree `team/wt-whispy-contract`, branch
  `agent/whispy-mqtt-contract`, commit `5d39180`.
- IoT: worktree `team/wt-iot-sense-node`, branch `agent/iot-sense-node`,
  commit `aca439e7`.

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

## IoT landed (`aca439e7`)

`thoth/edge_bus.py` (paho pub, LWT-before-connect, 10k drop-oldest queue,
≤10 Hz/subject rate limits, contract QoS map), `edge_client.py`,
`edge_cmd.py` (actuate → `execute_actuator`, `cmd.ack.v1` with frozen
`success|failure|error` vocabulary), `thoth pair` → `/v1/edge/register`
→ `/etc/thoth/edge.json` 0600, `THOTH_PROFILE=sense` default in
`first-boot.sh` + golden image, root `release.yml` (all in-tree assets),
`bash -n` CI job. 27 new tests; room-node suite 249 pass / 2 env fails
(pyfftw absent → SigProc=None, K-class).

**Live check (plan check 1)**: local mosquitto anonymous + daemon →
retained online, `occupancy.v1` envelopes, actuate noop success ack,
unknown-action error ack, retained offline. Caught+fixed two real bugs:
paho2 `on_connect` ReasonCode vs int, and bus-start ordering vs the
edge-triggered first emit.

## Remaining

- IOT-F1/F2/F11 acceptance is live-lane by design (needs `MQTT_URL` +
  registered node); the local-broker smoke covers the same path — final
  GREEN needs a real Room1 run.
- `compose.yaml` image tags are best-known current; record digests into
  `release-candidate.json` when cut (MA-*).
- mDNS inside compose advertises the container IP unless brain runs
  host-networked or an avahi reflector exists — documented in
  `deploy/edge/README.md` §discovery.
- IOT-F2 broker-outage backfill relies on paho's QoS1 internal queue —
  occupancy/actuator.status publish at QoS 1 per contract; durable
  node-side replay remains the WS observation spool path.
