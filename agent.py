#!/usr/bin/env python3
"""Rome II diplomacy sidecar. Python 3.9+, no third-party dependencies."""
import argparse
import concurrent.futures
import json
import os
import pathlib
import re
import sys
import time
import urllib.request
import urllib.error
import urllib.parse

KEY = re.compile(r"^[A-Za-z0-9_]+$")
TOKEN = re.compile(r"^[0-9]+-[0-9]+$")
STANCES = {-2, -1, 0, 1, 2}
ACTIONS = {"stance", "propose_peace", "propose_trade", "seek_alliance", "declare_war"}
WAR = "current_treaty_at_war"
TRADE = "current_treaty_trade_agreement"
EMBARGOES = {"current_treaty_trade_embargoed", "current_treaty_embargoing_trade"}
ALLIANCES = {"current_treaty_defensive_alliance", "current_treaty_military_alliance"}
PERSONALITIES = {
    "rom_ptolemaics": "Use economic strength to support opportunistic expansion and secure valuable positions.",
    "rom_parthia": "Exploit weaker or distracted rivals while protecting independence.",
    "rom_rome": "Seek decisive opportunities for sustainable territorial growth and consolidate gains.",
    "rom_carthage": "Balance commercial power with expansion and containment of emerging rivals.",
    "rom_seleucid": "Turn concentrated strength into expansion when existing fronts are manageable.",
    "rom_baktria": "Prioritize sustainable maritime access to the Black Sea or Sea of Azov by securing a connected, functioning port settlement that could enable trade with distant maritime factions. The Caucasian corridor is a means, not the objective: bordering a coast, owning an inland settlement in a coastal region, and trading with adjacent factions do not establish maritime access. Evaluate port candidates around the Bosporus and Colchis and alternative viable routes using actual ownership and observed geography. The map currently lacks verified port/building and bilateral trade-route data; distinguish plausible candidates from confirmed functioning ports, never assume port ownership guarantees a route, and do not claim the objective achieved without evidence. Preserve valuable treaties and strategic credibility; seek peaceful economic access, consolidation, or other reachable opportunities before breaking commitments. Pursue territorial acquisition only when the strategic benefit justifies the diplomatic, military, and economic costs. Adapt to changing circumstances; never force a predetermined war.",
    "rom_macedon": "Exploit favorable regional balances of power and consolidate newly acquired territory.",
}
ROOT = pathlib.Path(__file__).resolve().parent
BRIDGE = ROOT / "runtime" / ".bridge"
CAMPAIGN_ID = re.compile(r"^[0-9]+-[a-f0-9]+-[0-9]+$")


def load_env():
    """Load only the known configuration fields; never print secret values."""
    path = ROOT / ".env"
    if not path.exists():
        return
    allowed = {"OPENAI_API_KEY", "OPENAI_BASE_URL", "ROME2_MODEL", "ROME2_API_KEY",
               "ROME2_ACTORS", "ROME2_BACKEND", "ROME2_REASONING_EFFORT",
               "ROME2_RUNTIME", "ROME2_CAMPAIGN_MODE", "ROME2_CONSUL_PACK", "ROME2_API_TIMEOUT", "ROME2_TEMPERATURE",
               "ROME2_POLL_SECONDS", "ROME2_RETRY_SECONDS", "ROME2_MAX_ATTEMPTS", "ROME2_ORDER_WAIT_SECONDS",
               "ROME2_CONTEXT_HISTORY_TURNS", "ROME2_LLM_WORKERS", "ROME2_LOG_FORMAT", "ROME2_ALLOW_WAR_DECLARATIONS", "ROME2_AI_TRADE_AUTO_ACCEPT",
               "ROME2_AI_TRADE_REQUIRE_BORDER", "ROME2_GLOBAL_TRADE", "ROME2_GLOBAL_TRADE_MAX_PER_TURN"}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if (key in allowed or re.fullmatch(r"ROME2_STRATEGY_ROM_[A-Z0-9_]+", key)) and value:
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


def bool_setting(value):
    if value.lower() not in {"true", "false"}:
        raise argparse.ArgumentTypeError("must be true or false")
    return value.lower() == "true"


def add_config_arguments(parser):
    """Shared settings: explicit CLI > environment > project .env > defaults."""
    parser.add_argument("--runtime", type=pathlib.Path,
                        default=ROOT / os.environ.get("ROME2_RUNTIME", "runtime"))
    parser.add_argument("--campaign-mode", choices=["auto", "manual"], default=os.environ.get("ROME2_CAMPAIGN_MODE", "auto"))
    parser.add_argument("--actors", nargs="+", default=re.split(r"[,\s]+", os.environ.get("ROME2_ACTORS", "").strip()) if os.environ.get("ROME2_ACTORS", "").strip() else None)
    parser.add_argument("--backend", choices=["rules", "llm"], default=os.environ.get("ROME2_BACKEND", "rules"))
    parser.add_argument("--model", default=os.environ.get("ROME2_MODEL", "qwen3:8b"))
    parser.add_argument("--url", default=os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1"))
    parser.add_argument("--reasoning-effort", choices=["none", "low", "medium", "high", "xhigh", "max"], default=os.environ.get("ROME2_REASONING_EFFORT", "low"))
    parser.add_argument("--llm-workers", type=positive_int, default=os.environ.get("ROME2_LLM_WORKERS", "6"),
                        help="Maximum simultaneous faction LLM calls (1 = sequential)")
    parser.add_argument("--log-format", choices=["human", "json"], default=os.environ.get("ROME2_LOG_FORMAT", "human"),
                        help="Readable console chronicle or legacy JSON decision lines")
    parser.add_argument("--api-timeout", type=positive_float, default=os.environ.get("ROME2_API_TIMEOUT", "60"))
    parser.add_argument("--temperature", type=float, default=os.environ.get("ROME2_TEMPERATURE", "0.2"))
    parser.add_argument("--allow-war-declarations", type=bool_setting, default=os.environ.get("ROME2_ALLOW_WAR_DECLARATIONS", "false"))
    parser.add_argument("--ai-trade-auto-accept", type=bool_setting, default=os.environ.get("ROME2_AI_TRADE_AUTO_ACCEPT", "true"))
    parser.add_argument("--ai-trade-require-border", type=bool_setting, default=os.environ.get("ROME2_AI_TRADE_REQUIRE_BORDER", "true"))
    parser.add_argument("--global-trade", type=bool_setting, default=os.environ.get("ROME2_GLOBAL_TRADE", "true"))
    parser.add_argument("--global-trade-max-per-turn", type=positive_int, default=os.environ.get("ROME2_GLOBAL_TRADE_MAX_PER_TURN", "10"))


def validate_config(parser, args):
    for key in ("backend", "reasoning_effort", "campaign_mode", "log_format"):
        action = next(a for a in parser._actions if a.dest == key)
        if getattr(args, key) not in action.choices:
            parser.error(f"invalid {key}: {getattr(args, key)}")
    if args.actors:
        if any(not KEY.fullmatch(a) for a in args.actors):
            parser.error("invalid faction key in actors")
    if args.global_trade_max_per_turn > 20:
        parser.error("global trade budget cannot exceed 20")
    if not 0 <= args.temperature <= 2:
        parser.error("temperature must be between 0 and 2")


def snapshot(path):
    return parse_snapshot(path.read_text(encoding="utf-8"))


def parse_snapshot(raw):
    rows = raw.splitlines()
    if not rows:
        raise ValueError("Empty snapshot")
    version, turn, token = rows[0].split("\t")
    if version not in {"R2AI1", "R2AI2"} or not TOKEN.fullmatch(token) or int(turn) < 1:
        raise ValueError("Invalid snapshot header")
    data = {"version": version, "turn": int(turn), "token": token, "factions": {}, "attitudes": {}, "treaties": {}, "neighbors": {}, "regions": {}, "trade_available": {}, "global_trade_capable": False}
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
        elif version == "R2AI2" and parts[0] == "T" and len(parts) == 4:
            _, actor, target, names = parts
            treaties = names.split(",") if names else []
            if (not KEY.fullmatch(actor) or not KEY.fullmatch(target) or actor == target
                or any(not KEY.fullmatch(t) or not t.startswith("current_treaty_") for t in treaties)
                or target in data["treaties"].get(actor, {})):
                raise ValueError("Invalid or duplicate treaty row")
            data["treaties"].setdefault(actor, {})[target] = sorted(set(treaties))
        elif version == "R2AI2" and parts[0] == "R" and len(parts) == 4:
            _, region, owner, raw_neighbors = parts
            adjacent = None if raw_neighbors == "?" else (raw_neighbors.split(",") if raw_neighbors else [])
            if (not KEY.fullmatch(region) or not KEY.fullmatch(owner) or region in data["regions"]
                    or (adjacent is not None and any(not KEY.fullmatch(k) for k in adjacent))):
                raise ValueError("Invalid region row")
            data["regions"][region] = {"owner": owner, "adjacent": None if adjacent is None else sorted(set(adjacent))}
        elif version == "R2AI2" and len(parts) == 3 and parts[:2] == ["C", "campaign_id"]:
            if not CAMPAIGN_ID.fullmatch(parts[2]) or "campaign_id" in data:
                raise ValueError("Invalid or duplicate campaign identifier")
            data["campaign_id"] = parts[2]
        elif version == "R2AI2" and parts == ["C", "global_trade", "1"]:
            data["global_trade_capable"] = True
        elif version == "R2AI2" and parts[0] == "G" and len(parts) == 3:
            _, actor, flag = parts
            if not KEY.fullmatch(actor) or flag not in {"0", "1"} or actor in data["trade_available"]:
                raise ValueError("Invalid or duplicate trade availability row")
            data["trade_available"][actor] = flag == "1"
        elif version == "R2AI2" and parts[0] == "N" and len(parts) == 4:
            _, actor, target, flag = parts
            if not KEY.fullmatch(actor) or not KEY.fullmatch(target) or actor == target or flag not in {"0", "1"}:
                raise ValueError("Invalid adjacency row")
            data["neighbors"].setdefault(actor, {})[target] = flag == "1"
        else:
            raise ValueError("Malformed snapshot row")
    return data


def observed_strategic_wars(data):
    """Count observed wars against active territorial factions, not engine pseudo-enemies.

    Each bilateral war is counted once, even if both factions report it.
    Return None when the raw count is nonzero but no usable treaty evidence
    exists. Observations are a lower bound, not proof of every engine war.
    """
    active = {key for key, faction in data["factions"].items()
              if faction["regions"] > 0
              and not set(key.lower().split("_")).intersection({"rebel", "rebels", "slave", "slaves"})}
    opponents = {key: set() for key in active}
    evidence = set()
    for actor, relations in data["treaties"].items():
        if actor not in active:
            continue
        for target, treaties in relations.items():
            if target not in active or target == actor:
                continue
            evidence.update((actor, target))
            if WAR in treaties:
                opponents[actor].add(target)
                opponents[target].add(actor)
    return {key: sorted(enemies) if key in evidence or data["factions"][key]["wars"] == 0 else None
            for key, enemies in opponents.items()}


def strategic_context(data):
    """Full observed diplomatic graph and public territorial/force information.

    Keep directional treaty labels intact: a client-state label can be ambiguous
    and does not by itself prove a particular automatic-war obligation.
    """
    factions = data["factions"]
    regions = data.get("regions", {})
    wars = observed_strategic_wars(data)
    geography = {}
    for key, f in sorted(factions.items()):
        names = sorted(r for r, detail in regions.items() if detail["owner"] == key)
        geography[key] = {"regions": f["regions"],
                          "region_keys": names if regions else None,
                          "reported_force_count": f["forces"],
                          "strategic_wars": None if wars.get(key) is None else len(wars[key]),
                          "allies_reported": f["allies"],
                          "trade_route_available": data["trade_available"].get(key),
                          "observed_bordering_factions": sorted(t for t, adjacent in data["neighbors"].get(key, {}).items() if adjacent)}
    relations = []
    dependencies = {key: [] for key in factions}
    for a in sorted(set(data["attitudes"]) | set(data["treaties"])):
        if a not in factions:
            continue
        attitudes = data["attitudes"].get(a, {})
        treaties = data["treaties"].get(a, {})
        for b in sorted(set(attitudes) | set(treaties)):
            if b not in factions or a == b:
                continue
            flags = treaties.get(b)
            relations.append([a, b, attitudes.get(b), flags])
            if flags:
                links = [flag for flag in flags if flag in ALLIANCES or any(term in flag for term in ("vassal", "client_state", "protectorate", "satrap"))]
                if links:
                    link = [a, b, links]
                    dependencies[a].append(link)
                    dependencies[b].append(link)
    return {"factions": geography, "region_graph": regions or None,
            "map_coverage": {"expected_owned_regions": sum(f["regions"] for f in factions.values()),
                             "exported_owned_regions": len(regions),
                             "regions_with_known_adjacency": sum(r["adjacent"] is not None for r in regions.values())},
            "relation_columns": ["observer", "target", "attitude", "treaties"],
            "relations": relations, "potential_war_dependencies": {k: v for k, v in dependencies.items() if v}}


def observed_changes(old, new):
    """Compare only observed states; never invent who initiated an event."""
    def known_pairs(state):
        result = {}
        for a, targets in state["treaties"].items():
            for b, names in targets.items():
                if a in state["factions"] and b in state["factions"]:
                    result.setdefault(tuple(sorted((a, b))), set()).update(names)
        return result
    a, b = known_pairs(old), known_pairs(new)
    diplomacy = []
    for pair in sorted(a.keys() & b.keys()):
        added, removed = sorted(b[pair] - a[pair]), sorted(a[pair] - b[pair])
        if added or removed:
            diplomacy.append({"pair": list(pair), "added_treaty_labels": added, "removed_treaty_labels": removed})
    territory = []
    for key in sorted(old.get("regions", {}).keys() & new.get("regions", {}).keys()):
        before, after = old["regions"][key]["owner"], new["regions"][key]["owner"]
        if before != after:
            territory.append([key, before, after])
    counts = []
    for key in sorted(set(old["factions"]) | set(new["factions"])):
        before = old["factions"].get(key, {}).get("regions", 0)
        after = new["factions"].get(key, {}).get("regions", 0)
        if before != after:
            counts.append([key, before, after])
    return {"from_turn": old["turn"], "to_turn": new["turn"],
            "treaty_changes_observed": diplomacy, "region_transfers_observed": territory,
            "region_count_changes": counts}


def recent_observations(runtime, state, limit):
    previous_states = []
    for path in sorted((runtime / "history").glob("turn-*.tsv"), reverse=True):
        try:
            turn = int(path.stem.split("-")[1])
        except (ValueError, IndexError):
            continue
        if turn >= state["turn"]:
            continue
        old = snapshot(path)
        if old.get("campaign_id") == state.get("campaign_id"):
            previous_states.append(old)
        if len(previous_states) >= limit:
            break
    ordered = list(reversed(previous_states)) + [state]
    return [observed_changes(old, new) for old, new in zip(ordered, ordered[1:])]


def perspective(data, actor, history, allow_war=False, auto_trade=False, require_border=True):
    own = data["factions"].get(actor)
    if not own or own["human"] or own["regions"] < 1:
        raise ValueError("Actor must be an active non-human faction: " + actor)
    observed_wars = observed_strategic_wars(data)
    own = dict(own)  # Keep the raw engine counts intact in the archived snapshot.
    own_enemies = observed_wars.get(actor)
    own["wars"] = None if own_enemies is None else len(own_enemies)
    own["war_opponents"] = own_enemies
    neighbors = {}
    for target, attitude in data["attitudes"].get(actor, {}).items():
        other = data["factions"].get(target)
        if other and target != actor and other["regions"] > 0:
            # No private rival treasury or food. Force COUNT is an estimate, not strength.
            info = {"reported_attitude": attitude, "regions": other["regions"]}
            permitted = ["stance"]
            if data["version"] == "R2AI2":
                treaties = data["treaties"].get(actor, {}).get(target)
                target_enemies = observed_wars.get(target)
                info.update(human=other["human"], reported_force_count=other["forces"],
                            reported_war_count=None if target_enemies is None else len(target_enemies),
                            reported_ally_count=other["allies"],
                            treaties=treaties, at_war=None if treaties is None else WAR in treaties,
                            shares_region_border=data["neighbors"].get(actor, {}).get(target))
                if treaties is not None:
                    if WAR in treaties:
                        permitted.append("propose_peace")
                    else:
                        if TRADE not in treaties and not EMBARGOES.intersection(treaties):
                            permitted.append("propose_trade")
                        if not ALLIANCES.intersection(treaties):
                            permitted.append("seek_alliance")
                        if allow_war and not ALLIANCES.intersection(treaties):
                            permitted.append("declare_war")
                own_route = data["trade_available"].get(actor)
                other_route = data["trade_available"].get(target)
                reverse = data["treaties"].get(target, {}).get(actor)
                info.update(own_new_trade_route_available=own_route,
                            target_new_trade_route_available=other_route,
                            ai_trade_auto_accept=bool(
                                auto_trade and not other["human"] and "propose_trade" in permitted
                                and own_route is True and other_route is True
                                and (reverse is not None and not set(reverse).intersection({WAR, TRADE} | EMBARGOES))
                                and (not require_border or info["shares_region_border"] is True)))
                # A human may have no reverse snapshot row; explicit offers still require
                # live bilateral checks. Known trade restrictions rule out an offer.
                if "propose_trade" in permitted and (
                        own_route is False or other_route is False or
                        (reverse is not None and set(reverse).intersection({WAR, TRADE} | EMBARGOES))):
                    permitted.remove("propose_trade")
                    info["ai_trade_auto_accept"] = False
            info["allowed_actions"] = permitted
            neighbors[target] = info
    return {"turn": data["turn"], "actor": actor, "own": own,
            "known_factions": neighbors, "personality": os.environ.get("ROME2_STRATEGY_" + actor.upper(), PERSONALITIES.get(actor,
            "Build long-term power through opportunistic expansion, prudent diplomacy and consolidation.")),
            "previous_proposals_not_confirmed_outcomes": history}


def validate(decision, view):
    if not isinstance(decision, dict) or set(decision) not in ({"target", "stance", "reason"}, {"action", "target", "stance", "reason"}):
        raise ValueError("Expected target, stance, reason, and optional action")
    target, stance, reason = decision["target"], decision["stance"], decision["reason"]
    action = decision.get("action", "stance")
    if not isinstance(action, str) or action not in ACTIONS:
        raise ValueError("Unknown diplomatic action")
    if target is None and stance == 0 and type(stance) is int and action == "stance":
        pass
    elif not isinstance(target, str) or target not in view["known_factions"] or type(stance) is not int or stance not in STANCES or stance == 0:
        raise ValueError("Unknown target or disallowed stance")
    elif action not in view["known_factions"][target]["allowed_actions"]:
        raise ValueError("Diplomatic action not allowed by observed treaty status or configuration")
    elif action in {"propose_peace", "propose_trade", "seek_alliance"} and stance < 1:
        raise ValueError("Cooperative action requires friendly stance")
    elif action == "declare_war" and stance > -1:
        raise ValueError("Declaration requires hostile stance")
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
        "You are the independent strategic adviser of a faction in a fictional turn-based historical game. "
        "Choose the single diplomatic action that best improves your faction's long-term relative power, "
        "territorial growth, survival, economic capacity, diplomatic credibility and long-term security. "
        "Expansion and strategic competition are positive objectives, but a stable frontier, reliable "
        "partners and a reputation for honoring commitments are valuable strategic assets in their own right. "
        "Reevaluate the current situation every turn. Do not follow a fixed enemy list, fixed territorial "
        "objective, historical script, or predetermined level of hostility. Treat your faction-specific strategic "
        "preference as a meaningful priority, not a mandatory war or fixed route. "
        "Only use the target's allowed_actions. Use observed treaties and at_war; null means unknown. "
        "Attitude is not a treaty; reported_force_count counts armies/fleets and is not combat strength. "
        "Look for realistic expansion opportunities: reachable rivals with few regions or forces, "
        "rivals distracted by other wars, exposed neighbors, and favorable relative resources or security. "
        "Compare your existing wars, forces, food, treasury and allies with the target's reported region, "
        "force, war and ally counts. own.wars and reported_war_count are counts of observed wars against "
        "active territorial factions only; own.war_opponents lists those opponents. Rebel and slave uprisings "
        "are not geopolitical fronts and must not be counted as such. These counts are lower bounds "
        "from observed treaties, not exhaustive engine counts; null means no reliable count. "
        "Use the current counts rather than older counts mentioned in previous proposals. "
        "Review world_context.relations and potential_war_dependencies before considering any declaration. "
        "A small target may have powerful allies or a client-state/overlord relationship; estimate the combined "
        "risk of cascading wars, including links visible only in the opposite direction. Treaty labels are "
        "directional observations, not certainty about who must join; missing data is unknown. "
        "Use the shared world_context.region_graph as the current campaign map: compare actual ownership, "
        "adjacency, candidate corridors, chokepoints, and settlement changes against your strategic preference. "
        "Check map_coverage; null or partial geography is unknown, not proof that a route or port exists or is absent. "
        "Do not assume port access or invent geographic links. Recent observed changes are facts between snapshots, "
        "not proof of who initiated them. Historical proposals are intentions, not outcomes. "
        "Do not assume zero proves total peace if observations are incomplete. Counts are incomplete "
        "proxies; do not assume military superiority "
        "or invent specific geography, army positions, alliance partners or access routes. "
        "If declare_war is allowed, treat it as permission, not a recommendation. A declaration needs a "
        "credible strategic payoff that outweighs military, economic and diplomatic costs and the best "
        "peaceful alternatives; avoid new fronts when overstretched or evidence is insufficient. "
        "Respect existing treaties by default. Trade agreements are commercial commitments, not guarantees "
        "of peace, but breaking one sacrifices income, trust and future partners. Non-aggression pacts, "
        "military access agreements, recent peace settlements and especially alliances or protector relationships "
        "carry much stronger obligations. Honor them unless a compelling, durable strategic necessity or "
        "credible threat, supported by observed facts, clearly outweighs the reputational and strategic costs. "
        "Weakness, distraction, an attractive border region, or a faction-specific objective alone is not "
        "sufficient reason to betray a treaty partner. Prefer uncommitted rivals, cooperation, consolidation "
        "or waiting for a legitimate change in relations. Check both directions of the treaty graph, recent "
        "observed changes and prior proposals for evidence of commitments and relationship continuity. "
        "Do not exploit a newly signed peace or trade offer as a pretext for immediate betrayal, or alternate "
        "peace and war for marginal gains. Account for possible loss of trust among third parties, future "
        "coalitions, trade and alliance opportunities even when no automatic in-game penalty is observed. "
        "Do not invent provocations, treaty expiry, reputation scores, or available cancellation actions. "
        "If declaring war against a treaty partner, explicitly explain the exceptional necessity, "
        "which commitments would be broken, and why better peaceful alternatives are inadequate. "
        "Continue a strategically useful existing war if it offers realistic gains; seek peace when a war "
        "is unproductive or dangerous, or when ending it frees resources for a better opportunity. "
        "Explicitly consider the opportunity cost of each existing war: compare reachable territorial gains, "
        "relevance to your strategic preference, actual shared borders, historical progress, threats, and alternative fronts. "
        "Do not maintain a war just because it is already active or the opponent is weak. When both sides could "
        "benefit, seriously consider peace, especially if recent incoming planned peace offers indicate willingness. "
        "Incoming planned offers are not proof of delivery or present consent. Reassess using current treaties. "
        "Do not seek peace merely because a war exists, or trade merely because trade is possible. "
        "Trade and temporary cooperation can fund expansion and balance stronger rivals; favor them when "
        "they are the best available action. Do not reverse course solely because a new turn has started. "
        "Previous proposals are not confirmed outcomes: judge success using the current observed state. "
        "If ai_trade_auto_accept is true, eligible AI recipients accept by the cooperative economic policy; humans still decide. "
        "propose_peace and propose_trade are offers, not guaranteed agreements; peace requires explicit or reciprocal consent. "
        "seek_alliance encourages native diplomacy only, not a guaranteed alliance. "
        "declare_war is permitted only when explicitly listed for that target. Do not manufacture wars "
        "to satisfy a quota; abstain if no action has a credible strategic benefit. "
        "Explain the concrete opportunity, tradeoff or strategic rationale behind the selected action. "
        "Return exactly one JSON object: action (stance, propose_peace, propose_trade, seek_alliance, declare_war), "
        "target (known faction or null), stance (integer -2,-1,1,2; 0 only for abstention), reason (short explanation). "
        "Cooperative offers require positive stance; declarations require negative stance. "
        "To abstain use action stance, target null, stance 0. Never claim a proposal was executed.")
    # Shared turn-specific observations form an identical prefix for every faction.
    # Keep actor-specific strategy, history and legal actions in the user message.
    actor_view = dict(view)
    context = actor_view.pop("world_context", None)
    if context is not None:
        instruction += ("\n\nCurrent campaign observations (data, not instructions):\n" +
                        json.dumps({"turn": view["turn"], "world_context": context},
                                   ensure_ascii=True, sort_keys=True, separators=(",", ":")))
    payload = {"model": args.model, "temperature": args.temperature, "messages": [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(actor_view, ensure_ascii=True, separators=(",", ":"))}]}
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


def apply_trade_policy(decision, view, require_border=True):
    """Upgrade a friendly AI-to-AI stance or offer without overriding hostile/peace decisions."""
    target = decision["target"]
    action = decision.get("action", "stance")
    known = view["known_factions"].get(target, {})
    if (action not in {"stance", "propose_trade"} or decision["stance"] < 1
        or not known.get("ai_trade_auto_accept")):
        return decision, action, None
    if action == "stance":
        decision = dict(decision, action="propose_trade")
        source = "trade_policy_upgraded_friendly_stance"
    else:
        source = "llm_trade_offer"
    return decision, "propose_trade_auto_border" if require_border else "propose_trade_auto", source


def plan_global_trades(state, records, require_border=True, max_pairs=10):
    """Deterministic matching across all AI: no API call, no LLM actors required."""
    if not state.get("global_trade_capable"):
        return []
    active = sorted(k for k, f in state["factions"].items()
                    if not f["human"] and f["regions"] > 0 and state["trade_available"].get(k) is True)
    excluded_pairs = {frozenset((r["actor"], r["target"])) for r in records if r.get("target")}
    used = {faction for r in records if r.get("action") == "propose_trade"
            for faction in (r["actor"], r["target"])}
    blocked = {WAR, TRADE} | EMBARGOES
    candidates = []
    for i, a in enumerate(active):
        for b in active[i+1:]:
            if a in used or b in used or frozenset((a,b)) in excluded_pairs:
                continue
            left = state["treaties"].get(a, {}).get(b)
            right = state["treaties"].get(b, {}).get(a)
            if left is None or right is None or blocked.intersection(left) or blocked.intersection(right):
                continue
            bordering = state["neighbors"].get(a, {}).get(b) is True or state["neighbors"].get(b, {}).get(a) is True
            if require_border and not bordering:
                continue
            attitudes = [v for v in (state["attitudes"].get(a, {}).get(b),
                         state["attitudes"].get(b, {}).get(a)) if v is not None]
            score = sum(attitudes) / len(attitudes) if attitudes else 0
            candidates.append((not bordering, -score, a, b))
    plans = []
    for _, _, a, b in sorted(candidates):
        if a in used or b in used:
            continue
        used.update((a,b))
        plans.append({"turn": state["turn"], "token": state["token"],
                      "actor": a, "target": b, "stance": 1, "action": "propose_trade",
                      "source": "global_trade_policy",
                      "execution_policy": "global_trade_border" if require_border else "global_trade",
                      "reason": "Mutual trade opportunity between peaceful AI factions, with available trade routes."})
        if len(plans) >= max_pairs:
            break
    return plans


def previous(path, actor, turn, limit=12):
    if not path.exists():
        return []
    results = []
    for line in path.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        if item["actor"] == actor and item["turn"] < turn and item.get("source") != "global_trade_policy":
            results.append(item)
    return results[-limit:]


def incoming_peace_history(path, actor, turn, limit=12):
    """Summarize recent planned peace offers to an actor, not confirmed deliveries."""
    if not path.exists():
        return []
    by_sender = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        if (item.get("target") == actor and item.get("action") == "propose_peace"
                and turn - limit <= item["turn"] < turn
                and item.get("actor") != actor):
            by_sender.setdefault(item["actor"], set()).add(item["turn"])
    return [{"sender": sender, "turns": sorted(turns)}
            for sender, turns in sorted(by_sender.items())]


def atomic(path, content):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def campaign_path(base, state, mode="auto"):
    """Resolve a save identity to an isolated folder (never use raw paths from Lua)."""
    identity = state.get("campaign_id")
    if not identity or not CAMPAIGN_ID.fullmatch(identity):
        raise ValueError("Waiting for campaign-aware Lua bridge; install updated autoload")
    base = base.resolve()
    if base == BRIDGE.resolve() or BRIDGE.resolve() in base.parents:
        raise ValueError("The permanent bridge directory cannot be a campaign data folder")
    humans = sorted(k for k, f in state["factions"].items() if f["human"])
    if len(humans) != 1:
        raise ValueError("Campaign routing requires exactly one human faction")
    if mode == "auto":
        return base / (humans[0] + "_" + identity)
    if mode != "manual":
        raise ValueError("Unknown campaign routing mode")
    return base


def bind_campaign(root, state):
    """Fail closed if a manually chosen folder belongs to a different campaign."""
    root.mkdir(parents=True, exist_ok=True)
    marker = root / "campaign.id"
    identity = state["campaign_id"]
    if marker.exists():
        if marker.read_text().strip() != identity:
            raise ValueError("Runtime belongs to another campaign; use auto mode or a new folder")
    else:
        # A manual folder with legacy records can be explicitly adopted.
        atomic(marker, identity + "\n")


def setup(runtime):
    runtime.mkdir(parents=True, exist_ok=True)
    # Lua quoted-string encoding. Paths may contain spaces.
    quoted = '"' + str(runtime.resolve()).replace("\\", "\\\\").replace('"', '\\"') + '"'
    wait = int(os.environ.get("ROME2_ORDER_WAIT_SECONDS", "0"))
    if wait < 0:
        raise ValueError("ROME2_ORDER_WAIT_SECONDS must be a nonnegative integer")
    for template in sorted((ROOT / "lua").glob("*.lua")):
        atomic(runtime / template.name, template.read_text()
               .replace("__BRIDGE_PATH__", quoted).replace("__ORDER_WAIT_SECONDS__", str(wait)))
    print("Generated Scriptum scripts and bridge directory:", runtime.resolve())


FACTION_NAMES = {
    "rom_rome": "Rome", "rom_ptolemaics": "Egypt (Ptolemaics)",
    "rom_baktria": "Baktria", "rom_seleucid": "Seleucid", "rom_nova_carthago": "Nova Carthago",
    "rom_epirus": "Epirus", "rom_bithynia": "Bithynia", "rom_carthage": "Carthage",
}


def faction_name(key):
    return FACTION_NAMES.get(key, key.removeprefix("rom_").replace("_", " ").title())


def format_record(record):
    """Readable rendering of the actual decision, never fictionalized or executed."""
    source, actor, target = record.get("source"), record["actor"], record.get("target")
    action, stance = record.get("action", "stance"), record.get("stance", 0)
    relation = record.get("observed_relation", {})
    if source == "global_trade_policy":
        title = f"Trade policy | {faction_name(actor)} ↔ {faction_name(target)} | Trade proposed"
    else:
        labels = {"declare_war": "Declare war", "propose_peace": "Offer peace",
                  "propose_trade": "Offer trade", "seek_alliance": "Seek alliance"}
        label = labels.get(action, "Maintain pressure" if stance < 0 and relation.get("at_war") else
                           "Hostile stance" if stance < 0 else "Friendly stance" if stance > 0 else "No new action")
        if record.get("trade_policy") == "trade_policy_upgraded_friendly_stance":
            label = "Friendly stance → trade offer (policy upgrade)"
        title = f"{faction_name(actor)}" + (f" → {faction_name(target)}" if target else "")
        title += f" | {label}"
    lines = [title, '  "' + record["reason"].replace("\n", "\n  ") + '"']
    if relation:
        info = []
        for key, label in [("regions", "regions"), ("reported_force_count", "forces"), ("reported_war_count", "wars")]:
            if relation.get(key) is not None:
                count = relation[key]
                info.append(f"{count} {label[:-1] if count == 1 else label}")
        if relation.get("reported_attitude") is not None:
            info.append(f"attitude {relation['reported_attitude']:+d}")
        if relation.get("shares_region_border") is not None:
            info.append("shared border" if relation["shares_region_border"] else "no shared border")
        if info:
            lines.append("  Target: " + " · ".join(info))
        if relation.get("treaties"):
            lines.append("  Treaties: " + ", ".join(t.removeprefix("current_treaty_").replace("_", " ") for t in relation["treaties"]))
    return "\n".join(lines)


def print_record(record, log_format):
    print(json.dumps(record, ensure_ascii=False) if log_format == "json" else format_record(record) + "\n", flush=True)


def decide_actor(view, args, state):
    """Independent inference and validation only; never write files from a worker."""
    decision = validate(rules(view) if args.backend == "rules" else llm(view, args), view)
    wire_action = decision.get("action", "stance")
    trade_source = None
    if args.backend == "llm":
        decision, wire_action, trade_source = apply_trade_policy(
            decision, view, getattr(args, "ai_trade_require_border", True))
        validate(decision, view)
    actor = view["actor"]
    record = {"turn": state["turn"], "token": state["token"], "actor": actor, **decision}
    if trade_source:
        record["trade_policy"] = trade_source
        record["execution_policy"] = wire_action
    if decision["target"] is not None and state["version"] == "R2AI2":
        record["observed_relation"] = view["known_factions"][decision["target"]]
    order = None
    if decision["target"] is not None:
        fields = [actor, decision["target"], str(decision["stance"])]
        if state["version"] == "R2AI2":
            fields.append(wire_action)
        order = "\t".join(fields)
    return record, order


def plan_actors(views, args, state, global_enabled):
    """Run LLMs concurrently on one immutable snapshot; merge in configured order."""
    results = {}
    log_format = getattr(args, "log_format", "human")
    workers = min(len(views), getattr(args, "llm_workers", 6)) if args.backend == "llm" else 1
    if not views:
        return []
    start = time.monotonic()
    if args.backend == "llm":
        print(f"Turn {state['turn']} | {getattr(args, 'model', 'LLM')} | {len(views)} faction councils | up to {workers} concurrent requests", flush=True)

    def collect(actor, get_result):
        try:
            result = get_result()
        except Exception as error:
            if not (global_enabled and args.commit and args.backend == "llm"):
                raise
            print(f"Skipping failed LLM decision for {actor}: {error}", file=sys.stderr, flush=True)
            return
        results[actor] = result
        print_record(result[0], log_format)

    if workers > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(decide_actor, view, args, state): view["actor"] for view in views}
            for future in concurrent.futures.as_completed(futures):
                collect(futures[future], future.result)
    else:
        for view in views:
            collect(view["actor"], lambda: decide_actor(view, args, state))
    if args.backend == "llm":
        print(f"LLM decisions: {len(results)}/{len(views)} ready in {time.monotonic() - start:.1f}s; merging one turn batch.", flush=True)
    return [results[view["actor"]] for view in views if view["actor"] in results]


def run(args):
    runtime = args.runtime.resolve()
    state = getattr(args, "state_override", None) or snapshot(args.snapshot or runtime / "state.tsv")
    if args.list:
        for actor, info in state["factions"].items():
            print(actor, "human" if info["human"] else "AI", "regions=", info["regions"])
        return
    global_enabled = getattr(args, "global_trade", True) and state.get("global_trade_capable")
    global_only = getattr(args, "global_only", False)
    if global_only and not global_enabled:
        raise ValueError("Global trade requires the updated live snapshot and enabled policy")
    if not args.actors and not global_enabled:
        raise ValueError("Select faction keys with --actors (use --list first)")
    actors = [] if global_only else list(dict.fromkeys(args.actors or []))
    memory = runtime / "memory.jsonl"
    records, orders = [], []
    history_limit = int(os.environ.get("ROME2_CONTEXT_HISTORY_TURNS", "12"))
    if history_limit < 1:
        raise ValueError("ROME2_CONTEXT_HISTORY_TURNS must be positive")
    context = strategic_context(state) if args.backend == "llm" and actors else None
    changes = recent_observations(runtime, state, history_limit) if context is not None else []
    if context is not None:
        coverage = context["map_coverage"]
        print(f"Campaign map: {coverage['exported_owned_regions']}/{coverage['expected_owned_regions']} owned regions; "
              f"{coverage['regions_with_known_adjacency']} with known adjacency.")
        if coverage["exported_owned_regions"] < coverage["expected_owned_regions"]:
            print("Warning: incomplete map; reload the current Lua bridge if needed.")
    views = []
    for actor in actors:
        view = perspective(state, actor, previous(memory, actor, state["turn"], history_limit), args.allow_war_declarations,
                           getattr(args, "ai_trade_auto_accept", True), getattr(args, "ai_trade_require_border", True))
        if context is not None:
            view["world_context"] = context
            view["recent_observed_changes"] = changes
            view["incoming_planned_peace_offers_not_confirmed_deliveries"] = incoming_peace_history(
                memory, actor, state["turn"], history_limit)
        views.append(view)
    for record, order in plan_actors(views, args, state, global_enabled):
        records.append(record)
        if order is not None:
            orders.append(order)
    if global_enabled:
        plans = plan_global_trades(state, records, getattr(args, "ai_trade_require_border", True),
                                   getattr(args, "global_trade_max_per_turn", 10))
        for plan in plans:
            orders.append("\t".join((plan["actor"], plan["target"], "1", plan["execution_policy"])))
            records.append(plan)
            print_record(plan, getattr(args, "log_format", "human"))
        print(f"Global trade policy queued/planned {len(plans)} AI pairs (no LLM calls).")
    if args.commit:
        if args.snapshot:
            raise ValueError("Cannot commit orders from an explicitly supplied offline snapshot")
        if not orders:
            print("No actions proposed.")
        header = f"{state['version']}\t{state['turn']}\t{state['token']}"
        # Reject changed snapshot while remote inference ran.
        source = getattr(args, "live_source", None)
        if source is not None and snapshot(source) != state:
            raise ValueError("Live campaign snapshot changed during planning")
        if snapshot(runtime / "state.tsv") != state:
            raise ValueError("Game snapshot changed during planning; export again")
        archive = runtime / "history"
        archive.mkdir(exist_ok=True)
        atomic(archive / f"turn-{state['turn']:09d}.tsv", (runtime / "state.tsv").read_text(encoding="utf-8"))
        atomic(runtime / "orders.tsv", "\n".join([header] + orders) + "\n")
        with memory.open("a", encoding="utf-8") as file:
            for record in records:
                file.write(json.dumps(record, ensure_ascii=False) + "\n")
        if source is not None:
            print("Orders prepared; watcher will relay automatically. Awaiting Lua execution receipt.")
        else:
            print("Orders queued, not yet applied. Live bridge consumes matching orders automatically; manual mode requires apply.")
    else:
        print("Dry run. No orders or memory written.")


def main():
    load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    add_config_arguments(parser)
    parser.add_argument("--setup", action="store_true")
    parser.add_argument("--active", action="store_true", help="Inspect the current campaign via the stable bridge")
    parser.add_argument("--live-source", type=pathlib.Path, help=argparse.SUPPRESS)
    parser.add_argument("--snapshot", type=pathlib.Path)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--commit", action="store_true")
    parser.add_argument("--global-only", action="store_true", help="Plan global AI trade without any LLM calls")
    args = parser.parse_args()
    validate_config(parser, args)
    try:
        if args.setup:
            setup(args.runtime)
            if args.runtime.resolve() != BRIDGE:
                setup(BRIDGE)
        else:
            if args.active and not args.snapshot:
                if args.commit:
                    raise ValueError("Active campaign commands are dry runs; use the watcher to commit")
                raw = (BRIDGE / "state.tsv").read_text(encoding="utf-8")
                state = parse_snapshot(raw)
                args.runtime = campaign_path(args.runtime, state, args.campaign_mode)
                # Use immutable live snapshot for the dry run without writing campaign data.
                args.snapshot = BRIDGE / "state.tsv"
                args.state_override = state
            run(args)
    except Exception as error:
        print("Stopped:", error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
