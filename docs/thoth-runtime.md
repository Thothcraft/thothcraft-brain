
## Companion workspace

Owner-authenticated clients post `{device_id, action, data}` to
`/v1/thoth/companion`. Scope-limited tokens cannot use this endpoint. The
installation ID is a random, stable routing label. Removing an installation
suppresses presence until it explicitly rejoins. Revoke the login separately
to cut off access. A client goes offline after 75 seconds without a heartbeat.

- `sync` carries the client kind, display name and active accessories. It
  returns the common task graph, thread, device preferences and practice
  history. `handoff` asks the receiving workspace to bring up the same chat.
- `preview` expands up to eight template blocks without execution. `save`
  checks the digest against the submitted steps. `Run <name>` in companion
  chat prepares a task for approval. `/task <request>` asks the local planner
  for a new graph. Review parameters before launching. Training records
  reusable workflows in the local owner database. It does not tune model weights.
- `room` uses `THOTH_ROOM_NODE_URL` (HTTPS or a loopback tunnel) and
  `THOTH_ROOM_NODE_TOKEN`. Set the coordinator port on Room1. Google consent
  and tokens stay with Edge Brain. The client returns the complete Google
  loopback redirect for state verification.
- Enable the updated Bedrock behavior pack and bridge in `deploy/city`.
  Configure `THOTH_CITY_URL` and `THOTH_CITY_TOKEN` on Edge Brain. Each
  `rehearse` replaces the active route in this single-owner world. Check
  the world report for waiting, walking or arrived. A queued request alone
  does not confirm that the player reached the destination.
- Reality checks are off initially. A per-owner timer uses the selected
  IANA time zone and quiet hours. Open workspaces can receive cues through
  sync. Delivery while clients are suspended requires an OS push service.
  The last 100 exercise outcomes are kept on Edge Brain.
