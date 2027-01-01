# Rome II AI Diplomacy — v0.1 experimental prototype

This is an original sidecar for the owner's installed copy of Total War: Rome II.
It does not contain game assets, replace the game executable, or edit save files.
It is not an installed or fully autonomous mod yet.

## Live watcher — centralized configuration

On a fresh checkout, copy `.env.example` to `.env` and add your own API key.
Edit `.env` to configure the API endpoint/key, `ROME2_MODEL`,
`ROME2_REASONING_EFFORT`, `ROME2_ACTORS` (comma-separated faction keys),
`ROME2_BACKEND`, `ROME2_API_TIMEOUT`, `ROME2_TEMPERATURE`, `ROME2_RUNTIME`,
`ROME2_CAMPAIGN_MODE`,
`ROME2_POLL_SECONDS`, `ROME2_RETRY_SECONDS`, and `ROME2_MAX_ATTEMPTS`.
GPT-6 on the OpenAI endpoint uses reasoning effort instead of temperature.
CLI flags override environment variables, which override `.env` defaults.
Restart the watcher after changing settings. The API key is never printed.

From a normal Mac terminal:

    ./run.sh setup     # generate the Lua bridge scripts
    ./run.sh restart   # stop existing watcher and run with current settings
    ./run.sh test      # dry-run all configured factions against current snapshot
    ./run.sh list      # list factions in current snapshot
    ./run.sh stop      # stop active watcher safely

`./run.sh watch` starts the watcher in the foreground (Ctrl-C stops it).
For a detached watcher, stop first, then run
`nohup ./run.sh watch >> runtime/watch.log 2>&1 &`.
### Automatic recovery after loading a save (experimental)

Rome II resets campaign Lua variables and callbacks when reloading a save or
returning from battle. A manually invoked bridge therefore stops exporting
until reinstalled in the new Lua environment.

For persistent registration, close Rome II completely, then run from your
normal terminal:

    ./run.sh autoload-install
    ./run.sh autoload-status
    ./run.sh restart

The installer appends a small, permanent R2AI dispatcher to the startup script inside
your locally installed Consul Scriptum Workshop pack, keeping a byte-for-byte
backup beside it. It supports only the verified dependency-free PFH4 layout,
refuses unexpected formats, and never distributes the mod pack. The install
is idempotent. It loads the generated Lua from the fixed
`runtime/.bridge/` directory, regardless of campaign data location.
For inspection only, `./run.sh autoload-prepare` writes a
verified patched copy under the ignored runtime directory without touching
the Workshop pack. Set `ROME2_CONSUL_PACK` in .env or pass `--pack` if the
actual loaded pack is in a different location. Steam may replace a modified
Workshop pack on update; run status and install again after updates, with the
game closed. To undo the hook, close the game and run `./run.sh autoload-restore`.

On campaign startup the hook registers the live bridge on
`FirstTickAfterWorldCreated`. It deliberately waits for the next human
`FactionTurnStart` before exporting or applying orders: loading midway through
a turn or returning from battle does not establish a safe human-turn context.
If registration succeeded but you want to export immediately during your own
turn, use `dofile("/absolute/project/runtime/.bridge/r2ai_live.lua")` in
Consul Scriptum. Do not use this if the campaign identity hook failed.

Check `runtime/.bridge/lifecycle.log` for startup registration, exports,
individual engine calls and application failures, `runtime/.bridge/apply_receipt.tsv`
for the last Lua batch receipt (started, processed or failed), and
`runtime/watch.log` (when running the watcher with nohup) for planning and
snapshot gaps. A processed receipt means the Lua batch returned successfully,
not that all treaties changed. Verify outcomes in the following snapshot.
If the game does not load the hook, restore the pack and use
the manual fallback. Save-reload behavior still needs a real in-game test.
The hook does not end turns or directly edit save files. It uses the game's
named-value save/load API to persist an R2AI campaign identifier in normal saves.

### Automatic campaign routing

Set these two values in your project `.env`:

    ROME2_RUNTIME=runtime/campaigns
    ROME2_CAMPAIGN_MODE=auto

In auto mode, each distinct save lineage gets a subdirectory named
`<human_faction>_<campaign_id>` below your chosen parent. Each directory
contains its own snapshot, orders, memory and campaign identity marker.
Two independent campaigns with the same faction get distinct IDs; a save
reload or a branch of an already identified save uses the same ID.
The identifier is generated on first load and stored in the next normal
in-game save. Old saves created before the hook was installed must be saved
once with the hook to retain the identity on subsequent reloads.

If you prefer an exact manually named folder instead:

    ROME2_RUNTIME=runtime/epirus
    ROME2_CAMPAIGN_MODE=manual

Manual mode binds that folder to the first campaign identity it observes and
refuses to mix another campaign into it. Use a new folder for another campaign.
Existing legacy records are not moved automatically; only choose an old manual
folder if it really belongs to the save you are playing.

After the one-time dispatcher upgrade above, changing the parent folder or
mode requires only `./run.sh restart`; no pack reinstall, no Lua path edits.
Leave the same watcher running to switch between saves under auto mode.
The live transport is fixed at `runtime/.bridge/`. The watcher copies each
snapshot to the appropriate campaign folder, plans there, and relays orders
only if the game still has the same live snapshot. By default the Lua timer
waits for the planner until the human turn ends; an optional wall-clock
timeout can be configured using `ROME2_ORDER_WAIT_SECONDS` (0 = no wall-clock
timeout). Changes to this setting take effect when the generated live Lua
script is reloaded. Per-turn duplicate protection remains.

If upgrading from the old per-folder watcher, stop it while the game is closed
using `./run.sh stop --legacy --runtime <old-folder>`. Then install the new
dispatcher once and run the normal watcher. Existing folders are preserved.
Actual save/load identity persistence still requires in-game verification.

## Quick offline demo (no game, no model, no API key)

From this directory, on Mac Terminal:

    python3 -m unittest discover -s tests -v
    python3 agent.py --snapshot examples/state.tsv --list
    python3 agent.py --snapshot examples/state.tsv --actors rom_ptolemaics rom_parthia --backend rules

Example data is synthetic and does not represent the user's actual campaign.
This uses a deterministic rules baseline, NOT an LLM. It is useful for testing
the input/output contract without paying for API calls.

## Architecture

Rome II Lua export -> state.tsv -> Python planner -> validated orders.tsv -> Lua apply.
The planner offers either a deterministic baseline or an OpenAI-compatible
chat completion endpoint. One model call per selected AI faction; each receives
its own resources, a list of known eligible factions, the available attitude
scores, and prior proposals. Rival private resources are omitted, although
region counts are treated as public information in this prototype.

The legacy bridge (R2AI1) supports strategic stance only. The experimental
live R2AI2 bridge also exports current treaties and region-border observations,
and lets agents propose peace or trade agreements, seek a native alliance,
or (if explicitly enabled) declare war. It reports army/fleet counts, not
exact military strength, and keeps rival treasuries and food private. An
attitude is not a treaty. The native AI retains control of battles,
recruitment and military movement.

### Readable campaign chronicle and parallel LLM calls

By default the watcher prints a turn heading followed by faction names,
planned diplomatic actions, original model explanations and compact target
statistics as each decision completes. The JSON proposal records in each
campaign's `memory.jsonl` are unchanged. Game-side receipts remain separate;
printed plans are not confirmations of execution.

Configure `ROME2_LLM_WORKERS=6` (or `--llm-workers 6`) to bound concurrent
independent API calls. Set it to 1 for sequential calls or reduce it if your
provider rate-limits requests. Every faction sees the same snapshot and
history; workers never write orders or modify game state. Completed decisions
are collected in the configured actor order, validated, globally matched
for trade, and written once only if the snapshot is unchanged. The existing
per-faction failure fallback remains active when global trade is enabled.
The console reports elapsed planning time. Parallel calls do not reduce the
number of API calls or guarantee a particular speedup or cache hit rate.

Set `ROME2_LOG_FORMAT=json` (or `--log-format json`) for legacy JSON decision
lines. Convert an existing mixed console log or `memory.jsonl` without changing
it using `./run.sh format-log /absolute/path/to/log > readable.log`.
Restart the watcher to apply changed settings; no game reload is required.

### Strategic context and faction-specific preferences

The planner receives the full observed world diplomatic graph (directional
attitudes and treaty labels), private resources only for its own faction,
public territorial/force counts, and any observed alliance/client-state links
on either side of a potential target. This is deliberately broad strategic
intelligence, rather than limited to the actor's immediate diplomatic contacts.
Potential obligations are not treated as guaranteed engine behavior.

The updated Lua bridge exports region ownership and region adjacency using
the actual loaded campaign map. The entire observed world context is serialized
as compact JSON in a shared, turn-specific system-prompt prefix for every managed
faction; each actor's legal actions, strategy, resources and history remain in the
individual user message. This avoids duplicating the graph and allows compatible
providers to reuse a common prompt prefix. Map coverage is logged as exported
owned regions versus expected owned regions and regions with known adjacency.
Old snapshots remain compatible; missing or partial geography is unknown. Region
names and available trade routes do not prove a region has a port. Restart the
watcher and save/reload the campaign to activate new Lua export code; do not
reload the bridge manually after orders have already been processed this turn.
Use the generated `runtime/.bridge/r2ai_live.lua`, not a stale `/tmp` copy.

Each planned turn archives the snapshot in the campaign's `history/`
folder. The model receives recent observed treaty changes and territory
transfers, not invented causes or private intentions of other factions.
It also receives its own previous proposals and recent incoming planned peace
offers (deduplicated by sender and turn, not confirmed deliveries). Set `ROME2_CONTEXT_HISTORY_TURNS`
to control the recent history window (default 12). Historical full snapshots
are not recoverable from old proposal records; archived observations after
a save rollback may describe an earlier branch, and are not guarantees of
the present game state.

Optional `ROME2_STRATEGY_ROM_BAKTRIA` (or `ROME2_STRATEGY_<UPPERCASE_FACTION_KEY>`)
in .env supplies a flexible faction-specific preference. Bactria's default
prioritizes sustainable maritime access to the Sea of Azov and Black Sea,
by acquiring a connected, functional port settlement rather than merely
bordering coastal territory. The current map does not verify port buildings
or usable bilateral maritime trade routes; the model must distinguish candidate
ports from confirmed access and avoid claiming completion without evidence.
It should weigh the opportunity cost of continuing off-corridor wars versus
peace, respect existing treaties, and adapt to risks and alternatives rather
than blindly declare war to reach a static objective. Larger graphs and history windows
increase API input usage.

### Opportunistic expansion strategy

The LLM reevaluates current opportunities each turn rather than following
fixed territorial objectives or predetermined faction enemies. It considers
its existing fronts, own resources, rough relative force/region counts,
reported rival war and ally counts, proximity and known treaties. War counts
are derived from observed bilateral treaties with active territorial factions,
excluding rebels, slaves and landless factions. The original engine count
remains in the raw snapshot for diagnostics, while the LLM sees only the
observed strategic count (a lower bound) and its own known war opponents.
Peace, trade and diplomatic credibility are long-term strategic assets, not just
short-term instruments. The model should honor treaties by default, distinguish
commercial agreements from stronger non-aggression/access/peace commitments
and alliances, and account for third-party trust and reputation. Attacking a
treaty partner requires a compelling strategic necessity or credible threat,
not merely an attractive conquest; it must explain the commitments at stake
and why peaceful alternatives are inadequate. This is a prompt-level policy,
not a new hard treaty lock or engine reputation mechanic. Declarations remain
possible when justified; enable them with `ROME2_ALLOW_WAR_DECLARATIONS=true`. A player faction may be targeted
by a declaration, but is never itself controlled by the planner. There is no
war quota or persistent conquest script, and only one decision per managed
faction per turn. Native AI handles actual movements, recruitment and battles.

The information is deliberately incomplete; relative force counts are not
combat strength. The LLM's judgment and in-game outcomes are not guaranteed,
and direct declarations should be tested in a disposable save.

### Diplomatic offers (experimental R2AI2)

Save the campaign before reloading the bridge. Run `./run.sh setup` and restart
the watcher. The persistent dispatcher loads `runtime/.bridge/r2ai_live.lua`.
The next new turn exports R2AI2; R2AI1 remains supported for stance-only planning.
With R2AI2, the AI can make an offer against an observed eligible target.
Test with a synthetic state, without affecting the campaign:

    ./run.sh test --snapshot examples/state_v2.tsv --actors rom_rome

* Human-targeted peace/trade offers appear as custom messages in the Scriptum
  console after the planner applies the proposed stance. They do not invoke
  the game's native diplomatic offer popup.
* Run `r2ai_list_offers()` to list offers, `r2ai_accept_offer("rom_rome")`
  to explicitly accept Rome's current offer, or
  `r2ai_decline_offer("rom_rome")` to decline it.
  An offer expires at the end of your turn or on a new export.
* Accepted offers invoke the engine's scripted peace/trade command after
  rechecking both parties and treaty state. Two managed AI factions must
  independently propose the same agreement in the same turn before it can
  be executed; otherwise only their native stance is encouraged.
* Alliance intent only promotes a friendly stance (no verified native alliance
  proposal command). War declarations are off unless
  `ROME2_ALLOW_WAR_DECLARATIONS=true` in .env; a declaration is unilateral
  by nature. No direct player-controlled actor orders are accepted.
* Engine commands are queued, not confirmed immediately. The following
  snapshot shows actual treaties. Memory records actions as proposals, and
  records the observed relation at proposal time.

### Cooperative AI trade policy

`ROME2_AI_TRADE_AUTO_ACCEPT=true` is the default. A friendly LLM stance toward
an eligible AI faction is upgraded into a trade offer, and a new AI trade offer
is automatically accepted by policy without requiring simultaneous reciprocal
LLM decisions. This applies even if the recipient is unmanaged by the sidecar.
The system verifies neither faction is human, both are at peace, neither has an
existing agreement or embargo, and both report an unused potential trade route.
By default `ROME2_AI_TRADE_REQUIRE_BORDER=true` additionally requires adjacent
regions for automatic trade. Set it to false to allow more distant partners,
including potential maritime routes. The API reports general trade-route
availability, not a verified route for a specific faction pair. The border
check is a conservative proxy, not proof. Reciprocal AI offers and explicitly
accepted human offers still require available trade routes. Peace still requires
reciprocal consent or explicit player acceptance. Log records distinguish
LLM-chosen trade from policy-upgraded stances.

### Global economic policy (no additional LLM calls)

`ROME2_GLOBAL_TRADE=true` evaluates all active AI factions, including those not
listed in ROME2_ACTORS. Each turn it deterministically matches up to
`ROME2_GLOBAL_TRADE_MAX_PER_TURN=10` eligible pairs (maximum configurable 20),
at most one global agreement per participating faction. It excludes human
players, wars, embargoes, existing agreements, unknown bilateral treaty state,
and conflicts with managed diplomatic decisions. Both sides must report a
potential new trade route. `ROME2_AI_TRADE_REQUIRE_BORDER` also applies to global
trade. It does not change diplomatic stance or call the LLM; one failed LLM
decision cannot prevent the global pass in a committed live cycle.

New bridge snapshots advertise global-trade support and export treaty data
independently of reported attitude; older snapshots safely omit this policy
until the bridge is reloaded. Test the global economy without paid calls using
`./run.sh test --global-only` after a new supported snapshot is exported.
These are queued game commands, not verified outcomes.

The community [Rome II scripting reference](https://consulscriptum.com/reference/rome2-campaign-api)
documents treaty_details, adjacent_region_list, force_make_peace,
force_make_trade_agreement and force_declare_war; it does not document
a method to open a native diplomatic offer popup. The R2AI2 live integration
must be tested in a disposable campaign.

## First in-game experiment (requires compatibility testing)

Prerequisite: [Consul Scriptum — Rome II](https://steamcommunity.com/sharedfiles/filedetails/?id=3435375001).
Subscribe/enable it in the mod launcher, follow its [Scriptum guide](https://consulscriptum.com/guide/scriptum-manual).
The macOS port and this mod combination have **not** been tested. Do not try this
on your only copy of a valuable save. Create a separate campaign/save first.

1. Run:

       python3 agent.py --setup

   This generates two Lua scripts in the absolute runtime directory printed.
   No game files are modified by this command.
2. Using Scriptum's documented file-based script setup, copy the two generated
   Lua files (not the templates under lua/) into the game root that Scriptum
   uses, and add r2ai_export.lua and r2ai_apply.lua on separate lines in
   its consul.scriptum configuration. The Mac port may use a different game
   root or working directory than Windows; verify this in the game's launcher
   and Scriptum before proceeding. Both generated scripts have an absolute
   path to the same runtime folder.
3. Load a separate single-player test campaign. Click r2ai_export.lua in
   Scriptum. It should print the turn and generate runtime/state.tsv.
4. List actual factions:

       python3 agent.py --list

5. Select one or two non-human faction keys shown in that list. For example
   (only if these keys are actually present and not human controlled):

       python3 agent.py --actors rom_ptolemaics rom_parthia

   Review the dry-run proposals. Nothing has been queued yet.
6. If the output looks sensible, queue orders explicitly:

       python3 agent.py --actors rom_ptolemaics rom_parthia --commit

7. Without advancing the turn or switching campaigns, click r2ai_apply.lua
   once in Scriptum. It validates the snapshot token, turn, actors, targets and
   values, and sends only the native stance-promotion request. Observe how the
   AI acts after advancing a turn. A successful request is not a verified
   change in diplomacy. The scripts expect a shared Lua global environment
   between button invocations; this is a specific in-game test requirement.
8. Repeat export -> plan -> apply on a later turn if the first trial works.
   Do not re-export repeatedly on the same turn to stack promotions.

If the export or apply fails, stop; don't force it. The game interface is
reverse-engineered and Lua pcall cannot necessarily catch engine crashes.
Disable Scriptum/the custom scripts and restore your separate test save if
necessary. Changes to strategic preferences, once applied, may persist in
a saved campaign; merely disabling the script is not a rollback.

## Use a real LLM

Optional: install Ollama separately and pull a model, e.g. qwen3:8b. Ensure
Ollama is running locally. Then test inference without interacting with the game:

    python3 agent.py --snapshot examples/state.tsv --actors rom_ptolemaics         --backend llm --model qwen3:8b

For live planning, omit --snapshot. Add --commit only after reviewing a dry run.
For another OpenAI-compatible provider, pass --url and --model; set
ROME2_API_KEY in the environment if required. Do not put keys in source files.
The configured endpoint receives the faction observations and prior proposals.
The default is a local endpoint; no provider is contacted in rules mode.
The program fails closed on invalid responses, connection errors or stale
snapshots. Each dry run is a fresh inference, so a subsequent commit may differ.

## Memory, safety and limitations

- Each campaign's `memory.jsonl` saves queued **proposals**, not observed outcomes.
  Auto mode isolates independent campaigns by save identity. A save branch
  shares the original campaign identity; use a separate manual runtime if
  you want to maintain independent memory for alternate branches.
- Manual export/apply remains available. The live Lua integration can export
  and apply automatically while the watcher is running; confirm its callback
  is loaded in Scriptum before relying on it.
- At most one proposed action per active AI actor per cycle. Select any number
  of eligible faction keys in `ROME2_ACTORS`; no fixed faction limit. LLM calls
  are sequential, one per selected active faction, so planning time and API
  usage grow with the number of factions. Wait for planning before ending
  the human turn. The separate global trade action budget is unchanged.
- No arbitrary Lua from the model, no unilateral peace/trade, no save editing,
  no human-controlled actors, no battle commands. Direct declarations are opt-in.
- A model may return a syntactically valid but unwise preference. The rules
  baseline is intentionally conservative. No policy effectiveness or balance
  improvement has been demonstrated.
- Python tests exercise parsing, actor isolation, output validation and setup.
  The game bridge and the LLM backend still require real integration tests.

## Roadmap

1. Verify Mac Scriptum compatibility, read-only export, and file bridge.
2. Verify one native stance request in a disposable campaign.
3. Collect observed diplomatic changes across 20 turns; compare baseline, LLM,
   and vanilla AI. Add treaty/event observation and memory reconciliation.
4. Only then add automatic turn callbacks, timeouts, conflict arbitration, a
   stronger strategic planner and bounded action budgets.
5. If native API supports reliable state verification, expand to explicit
   diplomacy proposals. Keep the base game's real-time battle engine.

Community API references (reverse-engineered, not official):
- https://consulscriptum.com/reference/rome2-campaign-api
- https://consulscriptum.com/guide/scriptum-manual
