#!/usr/bin/env python3
"""Rome II diplomacy sidecar. Python 3.9+, no third-party dependencies."""
import argparse
import json
import os
import pathlib
import re
import sys
import urllib.request
import urllib.error
import urllib.parse

KEY = re.compile(r"^[A-Za-z0-9_]+$")
TOKEN = re.compile(r"^[0-9]+-[0-9]+$")
STANCES = {-2, -1, 0, 1, 2}
PERSONALITIES = {
    "rom_ptolemaics": "Protect trade and the Nile; prioritize stability and regional security.",
    "rom_parthia": "Protect independence and avoid costly multi-front conflicts.",
    "rom_rome": "Balance expansion, reliable partners, and consolidation.",
    "rom_seleucid": "Preserve imperial cohesion and reduce threats on multiple fronts.",
}
ROOT = pathlib.Path(__file__).resolve().parent


def load_env():
    """Load only the known configuration fields; never print secret values."""
    path = ROOT / ".env"
    if not path.exists():
        return
    allowed = {"OPENAI_API_KEY", "OPENAI_BASE_URL", "ROME2_MODEL", "ROME2_API_KEY",
               "ROME2_ACTORS", "ROME2_BACKEND", "ROME2_REASONING_EFFORT",
               "ROME2_RUNTIME", "ROME2_API_TIMEOUT", "ROME2_TEMPERATURE",
               "ROME2_POLL_SECONDS", "ROME2_RETRY_SECONDS", "ROME2_MAX_ATTEMPTS"}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if key in allowed and value:
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            os.environ.setdefault(key, value)



def positive_float(value):
    value = float(value)
    if not 0 < value < float("inf"):
        raise argparse.ArgumentTypeError("must be positive and finite")
    return value


def positive_int(value):
    value = int(value)
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return value


def add_config_arguments(parser):
    """Shared settings: explicit CLI > environment > project .env > defaults."""
    parser.add_argument("--runtime", type=pathlib.Path,
                        default=ROOT / os.environ.get("ROME2_RUNTIME", "runtime"))
    parser.add_argument("--actors", nargs="+", default=re.split(r"[,\s]+", os.environ.get("ROME2_ACTORS", "").strip()) if os.environ.get("ROME2_ACTORS", "").strip() else None)
    parser.add_argument("--backend", choices=["rules", "llm"], default=os.environ.get("ROME2_BACKEND", "rules"))
    parser.add_argument("--model", default=os.environ.get("ROME2_MODEL", "qwen3:8b"))
    parser.add_argument("--url", default=os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1"))
    parser.add_argument("--reasoning-effort", choices=["none", "low", "medium", "high", "xhigh", "max"], default=os.environ.get("ROME2_REASONING_EFFORT", "low"))
    parser.add_argument("--api-timeout", type=positive_float, default=os.environ.get("ROME2_API_TIMEOUT", "60"))
    parser.add_argument("--temperature", type=float, default=os.environ.get("ROME2_TEMPERATURE", "0.2"))


def validate_config(parser, args):
    for key in ("backend", "reasoning_effort"):
        action = next(a for a in parser._actions if a.dest == key)
        if getattr(args, key) not in action.choices:
            parser.error(f"invalid {key}: {getattr(args, key)}")
    if args.actors:
        if any(not KEY.fullmatch(a) for a in args.actors):
            parser.error("invalid faction key in actors")
        if len(set(args.actors)) > 5:
            parser.error("at most five managed factions")
    if not 0 <= args.temperature <= 2:
        parser.error("temperature must be between 0 and 2")


def snapshot(path):
    rows = path.read_text(encoding="utf-8").splitlines()
    if not rows:
        raise ValueError("Empty snapshot")
    version, turn, token = rows[0].split("\t")
    if version != "R2AI1" or not TOKEN.fullmatch(token) or int(turn) < 1:
        raise ValueError("Invalid snapshot header")
    data = {"turn": int(turn), "token": token, "factions": {}, "attitudes": {}}
    for row in rows[1:]:
        parts = row.split("\t")
        if parts[0] == "F" and len(parts) == 9:
            _, key, human, regions, forces, treasury, food, wars, allies = parts
            if not KEY.fullmatch(key) or key in data["factions"] or human not in {"0", "1"}:
                raise ValueError("Invalid or duplicate faction")
            data["factions"][key] = dict(human=human == "1", regions=int(regions),
                forces=int(forces), treasury=int(treasury), food=int(food),
                wars=int(wars), allies=int(allies))
        elif parts[0] == "A" and len(parts) == 4:
            _, actor, target, attitude = parts
            if not KEY.fullmatch(actor) or not KEY.fullmatch(target):
                raise ValueError("Invalid attitude key")
            data["attitudes"].setdefault(actor, {})[target] = int(attitude)
        else:
            raise ValueError("Malformed snapshot row")
    return data


def perspective(data, actor, history):
    own = data["factions"].get(actor)
    if not own or own["human"] or own["regions"] < 1:
        raise ValueError("Actor must be an active non-human faction: " + actor)
    neighbors = {}
    for target, attitude in data["attitudes"].get(actor, {}).items():
        other = data["factions"].get(target)
        if other and target != actor and other["regions"] > 0:
            # Do not reveal rival treasuries, forces or food to agents.
            neighbors[target] = {"reported_attitude": attitude, "regions": other["regions"]}
    return {"turn": data["turn"], "actor": actor, "own": own,
            "known_factions": neighbors, "personality": PERSONALITIES.get(actor,
            "Preserve the faction, pursue sustainable prosperity and avoid needless conflict."),
            "previous_proposals_not_confirmed_outcomes": history[-5:]}


def validate(decision, view):
    if not isinstance(decision, dict) or set(decision) != {"target", "stance", "reason"}:
        raise ValueError("Expected exactly target, stance, reason")
    target, stance, reason = decision["target"], decision["stance"], decision["reason"]
    if target is None and stance == 0 and type(stance) is int:
        pass
    elif not isinstance(target, str) or target not in view["known_factions"] or type(stance) is not int or stance not in STANCES or stance == 0:
        raise ValueError("Unknown target or disallowed stance")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise ValueError("Invalid reason")
    return decision


def rules(view):
    candidates = view["known_factions"]
    if not candidates:
        return {"target": None, "stance": 0, "reason": "No known eligible factions."}
    # Conservative baseline, not an LLM. Favor existing friendly relationships.
    target = max(candidates, key=lambda k: (candidates[k]["reported_attitude"], k))
    if candidates[target]["reported_attitude"] < 0:
        return {"target": None, "stance": 0, "reason": "No clearly friendly target; avoid a speculative shift."}
    return {"target": target, "stance": 1, "reason": "Encourage cooperation with the most favorable reported relationship."}


def llm(view, args):
    instruction = (
        "You are the strategic adviser of a faction in a fictional turn-based historical game. "
        "Use only the supplied observations. Reported attitude direction is not confirmed; "
        "do not treat it as a treaty or assume the faction is at war with a specific target. "
        "Choose at most one priority for the native diplomacy AI. "
        "Return exactly one JSON object with target (a known faction key or null), stance "
        "(integer -2 very unfriendly, -1 unfriendly, 1 friendly, 2 very friendly, or 0 for abstain), "
        "and reason (short explanation). Null target requires stance 0. "
        "Do not give operational orders or claim a proposal was executed. Avoid needless hostility.")
    payload = {"model": args.model, "temperature": args.temperature, "messages": [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(view, ensure_ascii=True)}]}
    headers = {"Content-Type": "application/json"}
    endpoint = urllib.parse.urlsplit(args.url)
    # An OpenAI credential is only sent to OpenAI's HTTPS API.
    api_key = os.environ.get("ROME2_API_KEY")
    if endpoint.scheme == "https" and endpoint.hostname == "api.openai.com":
        # GPT-6 defaults to reasoning, which disallows sampling controls.
        if args.model.startswith("gpt-6"):
            payload.pop("temperature", None)
            payload["reasoning_effort"] = args.reasoning_effort
        api_key = os.environ.get("OPENAI_API_KEY") or api_key
        if not api_key:
            raise ValueError("Set OPENAI_API_KEY in the project .env file")
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = urllib.request.Request(args.url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode(), headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=args.api_timeout) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        # Surface the API explanation without logging credentials or request contents.
        try:
            detail = json.loads(error.read(65536)).get("error", {})
            message = " ".join(str(detail.get(k, "")) for k in ("code", "param", "message")).strip()
        except (ValueError, AttributeError, OSError):
            message = "No structured error details returned."
        for secret in (api_key, os.environ.get("OPENAI_API_KEY"), os.environ.get("ROME2_API_KEY")):
            if secret:
                message = message.replace(secret, "[REDACTED]")
        message = re.sub(r"sk-[A-Za-z0-9_-]+", "[REDACTED]", message)
        raise ValueError(f"API HTTP {error.code}: {message[:1000]}") from None
    return json.loads(result["choices"][0]["message"]["content"])


def previous(path, actor, turn):
    if not path.exists():
        return []
    results = []
    for line in path.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        if item["actor"] == actor and item["turn"] < turn:
            results.append(item)
    return results[-5:]


def atomic(path, content):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def setup(runtime):
    runtime.mkdir(parents=True, exist_ok=True)
    # Lua quoted-string encoding. Paths may contain spaces.
    quoted = '"' + str(runtime.resolve()).replace("\\", "\\\\").replace('"', '\\"') + '"'
    for template in sorted((ROOT / "lua").glob("*.lua")):
        atomic(runtime / template.name, template.read_text().replace("__BRIDGE_PATH__", quoted))
    print("Generated Scriptum scripts and bridge directory:", runtime.resolve())


def run(args):
    runtime = args.runtime.resolve()
    state = snapshot(args.snapshot or runtime / "state.tsv")
    if args.list:
        for actor, info in state["factions"].items():
            print(actor, "human" if info["human"] else "AI", "regions=", info["regions"])
        return
    if not args.actors:
        raise ValueError("Select faction keys with --actors (use --list first)")
    actors = list(dict.fromkeys(args.actors))
    if len(actors) > 5:
        raise ValueError("MVP supports at most five managed factions")
    memory = runtime / "memory.jsonl"
    records, orders = [], []
    for actor in actors:
        view = perspective(state, actor, previous(memory, actor, state["turn"]))
        decision = validate(rules(view) if args.backend == "rules" else llm(view, args), view)
        record = {"turn": state["turn"], "token": state["token"], "actor": actor, **decision}
        records.append(record)
        if decision["target"] is not None:
            orders.append("\t".join((actor, decision["target"], str(decision["stance"]))))
        print(json.dumps(record, ensure_ascii=False))
    if args.commit:
        if args.snapshot:
            raise ValueError("Cannot commit orders from an explicitly supplied offline snapshot")
        if not orders:
            print("No actions proposed.")
        header = f"R2AI1\t{state['turn']}\t{state['token']}"
        # Reject changed snapshot while remote inference ran.
        if snapshot(runtime / "state.tsv") != state:
            raise ValueError("Game snapshot changed during planning; export again")
        atomic(runtime / "orders.tsv", "\n".join([header] + orders) + "\n")
        with memory.open("a", encoding="utf-8") as file:
            for record in records:
                file.write(json.dumps(record, ensure_ascii=False) + "\n")
        print("Orders queued, NOT applied. Click the apply script in Scriptum.")
    else:
        print("Dry run. No orders or memory written.")


def main():
    load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    add_config_arguments(parser)
    parser.add_argument("--setup", action="store_true")
    parser.add_argument("--snapshot", type=pathlib.Path)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    validate_config(parser, args)
    try:
        if args.setup:
            setup(args.runtime)
        else:
            run(args)
    except Exception as error:
        print("Stopped:", error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
