# City of Two Horizons — Living Civilization v2

## Design and deployment

This version expands the original desert capital to 480 × 672 blocks, with 2,853,987 non-air blocks across 88 build sectors. It retains the ceremonial entry, markets, citadel, gates, canals and pyramids, adding a western family ward and eastern academy, research campus and guest palace. The behavior pack is for **Minecraft Bedrock Edition 1.21.90 or later (current stable client/server recommended)**. It is not Java Edition and not a ready-made .mcworld; it constructs the world automatically in a fresh Flat world.

### Physical locations (world x,z, walkable level y=-54)

| District | Location | Function |
|---|---:|---|
| South entry | 0,216 | Monumental gates |
| Visitor residence | 147,203 | Guest palace courtyard, garden and lodge |
| Family ward | -147,74 | Shared family homes and gardens |
| Nursery | -153,52 | Infants and caregivers |
| Clinic | -126,61 | Family care |
| School | 147,13 | Students and teachers |
| Apprenticeship academy | 147,40 | Technical training |
| Research institute | 147,32 | Researchers and experiments |
| Archive / observatory | 147,82 | Knowledge records and observation |
| Royal council | 0,-117 | Governor Thoth, ruling council |
| Governor residence | 48,-65 | Palace precinct |
| Grand Library | -47,-151 | Civilization history and scholarship |
| Great pyramid | 0,-332 | Sealed chambers and architecture |
| Granary contract | -21,73 | 16 wheat → food stock, emerald payment |
| Masons' contract | 21,73 | 16 sandstone → treasury, emerald payment |
| Guards' contract | -21,110 | 8 rotten flesh → security, emerald payment |
| Archive contract | 21,110 | Book → treasury, emerald payment |

## 1. Quickest path: play locally on Bedrock

1. Download **Living-City.mcpack** and open it in Minecraft to import the behavior pack.
2. Create a **brand-new Creative Flat world**, enable cheats and activate *City of Two Horizons — Living Civilization*. Do not activate the previous city pack with this one. Do not build on an occupied world: the generator writes fixed coordinates x=-240..239, z=-416..255, y=-60..44.
3. Enter the Overworld and run in chat:

   ```
   /function city/build
   ```

4. Keep the game open. Wait for messages about completed sectors. If interrupted after the scheduler stops progressing, run `/function city/resume`. The generator records the last completed sector.
5. At completion, the script initializes the city population (92 logical inhabitants). Walk toward institutions to materialize visible citizens. The governor can be found at the council or his residence depending on the time of the 120-second civilization day. Interact with named villagers to obtain role-based dialogue. The first entrance grants **honored visitor** status and 3 reputation so you can enter the citadel; the pyramid seal still requires 8 reputation.
6. For gameplay, switch to Adventure or Survival as desired. `/function city/help` gives locations. `/scriptevent thoth:status` is an operator command. A regular player can speak to Thoth and citizens without console permission.
7. Local playback runs the simulation only while the game is ticking. To have the city continue when your mobile client is closed, deploy a dedicated server. A local world does not expose the Edge Brain policy bridge automatically.

## 2. Always-on Edge Brain server (recommended)

### Prerequisites

- Ubuntu 22.04+ x86-64 Edge Brain; official Minecraft Bedrock Dedicated Server (BDS) from https://www.minecraft.net/en-us/download/server/bedrock . Use the official current stable release and matching client version. Prefer the vendor instructions, verify license and system requirements yourself.
- Python 3.10+ (stdlib only) and a game-owned blank Flat world export. The implementation bundle does not distribute Minecraft binaries or Microsoft's assets, credentials or licenses.
- 4 GB of available server RAM is a reasonable starting reservation, not a measured workload. Benchmark at 20 ticks/s on your Edge Brain alongside GPT-OSS and Whisper before assigning more resources.

### Install the world and pack

1. Extract the official BDS distribution to e.g. `/opt/bedrock`; follow the bundled BDS setup guide. Stop the server before installing any world/pack.
2. From a Bedrock client create a **new empty Flat world without any active add-ons**, and export the .mcworld or copy its complete world folder (including level.dat and db/). Do not use a regular terrain world or your existing developed city.
3. Extract the implementation ZIP. From its root:

   ```bash
   python3 bridge/install_city.py \
     --bds-dir /opt/bedrock \
     --flat-world /path/to/empty-flat.mcworld \
     --pack /path/to/Living-City.mcpack \
     --confirm-new-flat
   ```

   The helper copies the blank world to a new `worlds/TwoHorizonsLiving` directory, installs the pack, writes the exact manifest reference to `world_behavior_packs.json`, and saves a backup of server.properties before setting the new level. It refuses an already-existing target world or pack, and rejects worlds with active add-ons. The Flat-world assumption is your explicit responsibility; the helper validates the world archive structure, not the terrain generator.

4. Create a local-only bridge token. Keep it private, in Edge Brain's credential store or a mode-0600 file:

   ```bash
   export THOTH_CITY_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))')"
   python3 bridge/edge_bridge.py --bds-dir /opt/bedrock --interactive
   ```

5. In the wrapper's BDS console, add your actual Xbox gamertag to the allowlist:

   ```
   allowlist add "YOUR GAMERTAG"
   ```

   Join from Windows/Android/iOS Bedrock with the Edge Brain's actual IP and UDP port 19132. Start from inside your LAN; use a private VPN for remote access rather than exposing the game or bridge publicly. No Edge Brain IP is assumed.
6. While connected, run this in the **BDS console**, not as an unprivileged player:

   ```
   function city/build
   ```

   Wait until construction reaches 88/88, the player is teleported to the southern gate, and the console emits `[TC_REPORT]` with `"status":"ready"`. World generation can take several minutes or longer.
7. Test `scriptevent thoth:status` from the console. BDS script logs must include `[TC_REPORT]`. If reports are only written to a content-log file, set `--content-log /actual/path/to/content.log` when running the bridge. Verify the log path on your server; it varies by version. Do not assume this transport works until this smoke test passes.
8. Once ready, use the example systemd unit as a starting point. Replace paths and service user with your existing Edge Brain service account, and supply a private environment file containing the token. Stop the initial interactive session before launching the service. Do not run two BDS instances against the same world.

### Smoke test and backup

- Inspect the Minecraft content log for missing block IDs, command syntax or Script API errors.
- Walk to the nursery, school, academy, council and visitor residence. Confirm named citizens appear and dialogue works.
- Disconnect all game clients for 5 minutes. Reconnect or refresh the local bridge; verify game day advances for at least two cycles. If the server pauses when empty or the script stops, adjust your BDS deployment; the engine does not simulate elapsed wall time during downtime.
- Run `scriptevent thoth:status` to see a report, approve a pending proposal through the bridge and check the new status; send an address and confirm the Thoth character repeats it during interaction.
- To back up, stop BDS gracefully with `stop`, then copy its world folder, including db/, and the behavior pack. Preserve the script's manifest UUID because world dynamic properties are associated with the pack. Never copy a live LevelDB database without a proper save/backup procedure.
- Test servers at 20, 50, then 92 logical residents. Record TPS/tick latency, BDS CPU, resident memory, visible entity count, time to build a sector, and concurrent Edge Brain inference performance.

## 3. Running architecture

**BDS owns the civilization** (not the LLM). The Bedrock script runs a deterministic government engine and projects its inhabitants into the physical city. Minecraft's native villagers provide visible motion and interactions. The simulation records names, households, age, roles, education, skills, health, wealth, happiness and visitor contacts. The physical world remains Minecraft's authoritative block/entity state.

| Life stage | Initial population |
|---|---:|
| Infants | 10 |
| Students | 18 |
| Apprentices | 12 |
| Adults | 40 |
| Elders | 11 |
| Thoth / governor | 1 |
| Total | 92 |

Population hard-cap: 99 living residents. Days run every 2,400 gameplay ticks (120 seconds at 20 TPS); the logical demographic year is 180 civilization days (about 6 real hours at full tick rate). A configurable fictional time scale is intentional.

The 40 adults begin as 8 farmers, 7 artisans, 5 builders, 4 guards, 4 teachers, 6 researchers, 4 officials, 2 caregivers. Elders contribute mentorship and research support. Pupils gain education, apprentices gain skills, adults receive jobs and ages progress; births under available capacity and sufficient food, retirement and mortality are recorded. Citizen allocation and routine production remain independent of Thoth.

### Local government and knowledge lifecycle

- Each day the engine calculates farms' production, household consumption, material production, maintenance, treasury revenues/wages and security changes.
- Officials may reassign labor within standing budgets/rules without approval. The government proposes exceptional grain imports, school expansion, security funding and research deployment.
- Technology progress is derived from researchers and elder mentorship. Irrigation, literacy, masonry and medicine are discoverable. Deployment proposals have fixed effects, treasury costs and explicit approval. The engine never auto-approves them.
- All major action results and history are retained in Minecraft world dynamic properties using paged, two-bank state saves.
- Citizen proxies materialize near the visitor in loaded chunks and are capped per heartbeat. Time-of-day activities select home, institution, court and council anchors. Visible movement relies on vanilla villager AI; placement and offscreen relocation are approximations, not continuous custom pathfinding.
- The visitor is not an ordinary citizen: every actual game join is recorded per player name and citizen dialogue recognizes repeat contacts. Thoth's character is a named, persistent governor avatar. Its dialogue provides report information and a governor address optionally written by the actual Thoth agent through the bridge.
- Dream reports are separate user-authored experiences. Do not fabricate physical game visits from dream reports or present fictional events as verified dreams; a narrative adaptation may be added explicitly as fictional world lore.

## 4. Thoth governance integration (no routine LLM calls)

The Python bridge owns the BDS child process. It observes compact JSON reports emitted by the pack and exposes an **authenticated loopback-only HTTP API**. Thoth's existing runtime can call this from the same Edge Brain. No external network API or experimental Minecraft HTTP module is used. Console access remains local; the bridge only exposes allowlisted policy and address commands.

| Method | Path | Purpose |
|---|---|---|
| GET | /health | BDS process health and presence of report |
| GET | /report | Latest report, age in seconds, last policy decision |
| POST | /refresh | Request new report |
| POST | /decision | Approve/reject a pending proposal |
| POST | /address | Provide a persistent in-game governor address (max 400 characters) |

Header: `Authorization: Bearer <private token>`. Server listens only on 127.0.0.1:8769.

Example:

```bash
curl -H "Authorization: Bearer $THOTH_CITY_TOKEN" http://127.0.0.1:8769/report
curl -X POST -H "Authorization: Bearer $THOTH_CITY_TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"id":"P1","decision":"approve"}' http://127.0.0.1:8769/decision
```

Use the actual pending proposal ID returned in the report. HTTP 202 only confirms command queued, not policy success. Inspect `lastDecision` and the next report for the in-game result. The game verifies console source, proposal status and actual budget; rejects unknown/resolved/invalid/overspending decisions.

The source adapter is `bridge/thoth_client.py`. Add it to the existing Edge Brain service as an optional governor tool; it does not create or modify the Thothcraft repository by itself.

```python
from thoth_client import CityGovernor
city = CityGovernor()
r = city.report()
# On a new pending proposal or periodic governance review:
# send report + approved policy constraints to Thoth's reasoning model,
# obtain structured {"id": "…", "decision": "approve" | "reject"}.
# Validate id against the actual pending list, then call:
# city.decide(proposal_id, decision)
# city.address("Welcome back. ...")  # fictional in-world governor statement
```

Recommended Thoth schedule: review new proposals upon detection, or batch at 30–60 minutes; maintain one local policy audit log, do not send every resident heartbeat to the model. If Thoth is offline, the civilization continues ordinary administration. Strategic proposals remain pending or expire after 90 civilization days.

## 5. Files and validation

- **Living-City.mcpack** — complete buildable behavior pack containing geometry, the JavaScript government engine and Minecraft adapter.
- **Living-City-Implementation.zip** — editable complete behavior_pack/, Edge Brain bridge and client, installer, service example, test suite and geometry-generation source.
- **Living-City-3D.png**, **Living-City-Atlas.png** — exact block-model render and masterplan.
- This guide — installation, contracts, architecture and smoke test.

Offline validation: generation of 2,853,987 non-air blocks, 21,005 placement commands, 88 sectors. Every generated cuboid was replayed against the intended voxel field. Pedestrian connectivity was checked through all new districts and both pyramid chambers with appropriate gates open. ZIP integrity, internal function paths, JavaScript syntax, deterministic 2,000-day simulation, initial population, education, research, treasury approval boundary, visitor memory, mortality and Python bridge validation were tested.

Run from implementation bundle:

```bash
node --test tests/civilization.test.js
python3 -m unittest discover -s tests -p 'test_*.py'
```

### Remaining work / honest limitations

This is an implementable prototype, not a tested production server. No live Bedrock binary/client or Edge Brain was accessible during creation. Script event signatures and command/block compatibility are based on documented stable API but must be verified at runtime. The bridge's BDS log transport and empty-server ticking require live smoke tests. The server is not installed or running yet. No modifications were pushed to the Thothcraft GitHub repositories.

Logical inhabitants are real persistent simulation records, but Bedrock representations are tagged native villagers (not custom age-matched models or a bespoke ibis-headed Thoth asset). The record is authoritative for age, school and research; native mob appearance/animation and vanilla trading may differ. A future resource pack can provide distinct infant, scholar and governor models. Government production and maintenance are abstract ledger operations, not physically dispatched tasks with mining, transport or building animations. Policy effects use predefined rules/technology unlocks, not automatically generated arbitrary code or architecture. A full logistics/pathfinding layer and production BDS profiling are next steps.

Official references: 
- https://www.minecraft.net/en-us/download/server/bedrock
- https://learn.microsoft.com/en-us/minecraft/creator/documents/scripting/versioning
- https://learn.microsoft.com/en-us/minecraft/creator/documents/scripting/events
- https://learn.microsoft.com/en-us/minecraft/creator/documents/bedrockserver/server-properties

Developer note: `behavior_pack/` is the actual finished pack source. `build_living_city.py` regenerates the base geometry and original construction functions in the current working directory; it is not the fully integrated pack build script, so preserve/merge the finished scripts, modified functions and manifest from behavior_pack/ if regenerating geometry. `render_verify.py` validates and renders the supplied voxel data. It uses NumPy and Pillow.

## Edge Brain deployment notes (gad-c, verified live on BDS 1.26.71.1)

- `bridge/make_flat.py <world>` turns a freshly generated BDS world into a Flat world
  (level.dat `Generator=2`, chunks cleared), so no client export is needed.
- Headless BDS never fires `schedule on_area_loaded` reliably and leaves new chunks
  ungenerated while `client-side-chunk-generation-enabled=true`. Set it to `false`.
  Construction is now driven by `scripts/main.js`: it owns one ticking area per sector
  (alternating names), waits until every chunk is resident, runs `tile_NN`, and checks
  the sector's base slab landed before advancing. 88/88 sectors verified in ~3 minutes.
- Script logs (`[TC_REPORT]`, `[TC_LOG]`) reach the bridge only with
  `content-log-console-output-enabled=true`.
- `bridge/edge_bridge.py` gained `--extra-host` (Docker bridge gateway for the brain
  container) and `--console-fifo` (owner-only FIFO for server-console commands).
- Service: `bridge/thoth-city.user.service` (user unit, MemoryMax=4G).
- The brain polls `/report` every 60 s (`server/thoth/city.py`); each pending proposal
  becomes a `city.policy` approval task, and the city's actual verdict (not the 202) is
  recorded on the task.
