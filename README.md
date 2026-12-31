# Rome II AI Diplomacy — v0.1 experimental prototype

This is an original sidecar for the owner's installed copy of Total War: Rome II.
It does not contain game assets, replace the game executable, or edit save files.
It is not an installed or fully autonomous mod yet.

## Live watcher — centralized configuration

On a fresh checkout, copy `.env.example` to `.env` and add your own API key.
Edit `.env` to configure the API endpoint/key, `ROME2_MODEL`,
`ROME2_REASONING_EFFORT`, `ROME2_ACTORS` (comma-separated faction keys),
`ROME2_BACKEND`, `ROME2_API_TIMEOUT`, `ROME2_TEMPERATURE`, `ROME2_RUNTIME`,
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
For automatic turn integration, load the generated `runtime/r2ai_live.lua`
through Consul Scriptum while a single-player campaign is loaded. It invokes
`r2ai_apply_verified.lua` from the same runtime directory.
Do not change `ROME2_RUNTIME` without also regenerating/reconfiguring the
in-game Lua bridge to point at that directory. The existing Lua bridge has
its own 300-second wait window. The watcher skips human-controlled or dead
factions and does not replay an already queued turn.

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

The only supported command is a native strategic-stance promotion from -2 to +2
(or abstain). A stance is a preference, not a treaty or declared war. The
reference's interpretation of attitude direction is uncertain; the agent is
told not to infer bilateral war status from it. The native AI retains control
of all diplomacy execution, battles, recruitment and movement.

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

- runtime/memory.jsonl saves queued **proposals**, not observed outcomes.
  Use separate runtime directories for independent campaigns to avoid memory
  mixing. For a user-defined directory, use --runtime consistently on setup
  and every command.
- Manual export/apply remains available. The live Lua integration can export
  and apply automatically while the watcher is running; confirm its callback
  is loaded in Scriptum before relying on it.
- Exactly one proposed stance per actor per cycle, up to five managed factions.
- No arbitrary Lua execution from the model, no forced peace/war, no save
  editing, no human-controlled actors, no battle commands.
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
