# Edge bring-up — Debian 12 mini PC

Core services (`brain`, `postgres`, `mosquitto`, `ollama`, `litellm`,
`whisper`, `piper`, `ntfy`, `syncthing`, `searxng`) start with:

```bash
cp .env.example .env && $EDITOR .env        # fill every REQUIRED var
touch mosquitto.passwd                       # node creds provisioned later
docker compose -f deploy/edge/compose.yaml config   # validate first
docker compose -f deploy/edge/compose.yaml up -d
```

`brain` listens on `:8080` — `curl http://<box>:8080/health` →
`{"ok": true, "profile": "edge", ...}`. Apps discover the box on the LAN
via `_thoth-edge._tcp` (mDNS) or a configured hostname.

## Models

Ollama pulls are manual the first time (bounded by box RAM — benchmark
before choosing bigger):

```bash
docker compose exec ollama ollama pull qwen2.5:7b-instruct
docker compose exec ollama ollama pull nomic-embed-text
```

`whisper` downloads the faster-whisper model on first request; piper
downloads its voice on first run. All three cache into named volumes.

## Profiles

- `ha` — Home Assistant (host networking; appliance integrations)
- `jobs` — playwright job container
- `backup` — restic job container (`docker compose exec restic restic -r /repo backup /backup`)

```bash
docker compose --profile ha --profile backup up -d
```

## Cloud relay

The edge reaches apps off-LAN through the cloud brain's tunnel — never an
inbound port. Register once with a user JWT:

```bash
curl -X POST https://api.thothcraft.com/v1/edge/register \
  -H "Authorization: Bearer <user-jwt>" \
  -d '{"kind":"edge","name":"gad-c","hostname":"gad-c.local"}'
# → {"node_id": ..., "token": ..., "mqtt": {...}}
```

Put `EDGE_CLOUD_URL` + `EDGE_TOKEN` in `.env`; `server/edge/tunnel_client`
reconnects forever. `EDGE_TUNNEL_VERSION=2` (default) enables stream frames
for SSE/WebSocket relay.

## MQTT node credentials

`/v1/edge/register` returns `{"mqtt": {"username": node_id, "password": token}}`.
Provision each node into the broker passwd file:

```bash
docker compose exec mosquitto \
  mosquitto_passwd -b /mosquitto/config/passwd <node_id> <token>
docker compose restart mosquitto
```

Brain's own broker account is `MQTT_URL` (`edge:<MQTT_PASSWORD>`) — add it
the same way. Mosquitto auth plugins are a later iteration.

## Discovery (mDNS)

`server/edge/mdns.py` advertises `_thoth-edge._tcp` when
`BRAIN_PROFILE=edge` and `EDGE_MDNS=1`. Inside compose the advertisement
carries the container IP — usable end-to-end only when the brain service
runs `network_mode: host` or an avahi reflector is installed on the host.
Until then the apps also accept a hostname/IP directly (staging notes for
Agent 3 list `http://<box-ip>:8080`).

## Rollback

The stack is additive next to the legacy install. Rollback =
`docker compose down` (volumes preserved); `down -v` also wipes
postgres/data — only with a backup. The live Railway profile is untouched
by anything here.
