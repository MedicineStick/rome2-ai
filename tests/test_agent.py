import pathlib
import argparse
import io
import json
import os
import types
import urllib.error
from unittest.mock import patch
import sys
import tempfile
import threading
import unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import agent
import format_log

ROOT = pathlib.Path(__file__).resolve().parents[1]

class Tests(unittest.TestCase):
    def setUp(self):
        self.state = agent.snapshot(ROOT / "examples/state.tsv")
        self.view = agent.perspective(self.state, "rom_ptolemaics", [])

    def test_baseline(self):
        self.assertEqual(agent.validate(agent.rules(self.view), self.view)["target"], "rom_parthia")

    def test_hidden_rival_state(self):
        self.assertNotIn("treasury", self.view["known_factions"]["rom_parthia"])

    def test_human_actor_rejected(self):
        with self.assertRaises(ValueError):
            agent.perspective(self.state, "rom_seleucid", [])

    def test_unknown_target_rejected(self):
        with self.assertRaises(ValueError):
            agent.validate({"target": "fake", "stance": 2, "reason": "test"}, self.view)

    def test_arbitrary_code_rejected(self):
        with self.assertRaises(ValueError):
            agent.validate({"target": "rom_parthia", "stance": 2, "reason": "test", "lua": "evil()"}, self.view)

    def test_bad_stance_rejected(self):
        for stance in [-3, 3, True, "2", 0]:
            with self.assertRaises(ValueError):
                agent.validate({"target": "rom_parthia", "stance": stance, "reason": "test"}, self.view)

    def test_abstain(self):
        agent.validate({"target": None, "stance": 0, "reason": "wait"}, self.view)

    def v2_snapshot(self, path):
        data = (ROOT / "examples/state.tsv").read_text().replace("R2AI1", "R2AI2", 1)
        data += ("T\trom_rome\trom_seleucid\tcurrent_treaty_at_war\n"
                 "T\trom_rome\trom_ptolemaics\t\n"
                 "N\trom_rome\trom_seleucid\t1\n"
                 "N\trom_rome\trom_ptolemaics\t0\n")
        path.write_text(data)
        return agent.snapshot(path)

    def test_v2_treaty_and_border_observations(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.v2_snapshot(pathlib.Path(d) / "state.tsv")
            view = agent.perspective(s, "rom_rome", [])
            enemy = view["known_factions"]["rom_seleucid"]
            self.assertTrue(enemy["at_war"])
            self.assertTrue(enemy["shares_region_border"])
            self.assertTrue(enemy["human"])
            self.assertEqual(enemy["reported_force_count"], 5)
            self.assertNotIn("treasury", enemy)
            self.assertIn("propose_peace", enemy["allowed_actions"])
            self.assertNotIn("propose_trade", enemy["allowed_actions"])
            neutral = view["known_factions"]["rom_ptolemaics"]
            self.assertFalse(neutral["at_war"])
            self.assertFalse(neutral["shares_region_border"])
            self.assertIn("propose_trade", neutral["allowed_actions"])
            self.assertNotIn("declare_war", neutral["allowed_actions"])
            enabled = agent.perspective(s, "rom_rome", [], allow_war=True)
            target = enabled["known_factions"]["rom_ptolemaics"]
            self.assertIn("declare_war", target["allowed_actions"])
            self.assertEqual(target["reported_war_count"], 0)  # known treaty is peaceful
            self.assertEqual(target["reported_ally_count"], s["factions"]["rom_ptolemaics"]["allies"])
            self.assertNotIn("treasury", target)
            self.assertNotIn("food", target)
            war = {"action": "declare_war", "target": "rom_ptolemaics", "stance": -1,
                   "reason": "Opportunity against a distracted neighboring rival."}
            self.assertEqual(agent.validate(war, enabled), war)
            with self.assertRaises(ValueError):
                agent.validate(war, agent.perspective(s, "rom_rome", [], False))

    def test_strategic_wars_exclude_slaves_rebels_and_landless(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self.v2_snapshot(pathlib.Path(tmp) / "state.tsv")
            factions = state["factions"]
            factions["rom_rome"]["wars"] = 4
            factions["rom_ptolemaics"]["wars"] = 1
            for key in ["rom_slaves", "rebels", "rom_landless"]:
                factions[key] = dict(factions["rom_ptolemaics"])
            factions["rom_landless"]["regions"] = 0
            for key in ["rom_slaves", "rebels", "rom_landless"]:
                state["treaties"]["rom_rome"][key] = [agent.WAR]
            # Reverse-only or bilateral observations count the same real war once.
            state["treaties"]["rom_seleucid"] = {"rom_rome": [agent.WAR]}
            wars = agent.observed_strategic_wars(state)
            self.assertEqual(wars["rom_rome"], ["rom_seleucid"])
            self.assertEqual(wars["rom_seleucid"], ["rom_rome"])
            self.assertEqual(wars["rom_ptolemaics"], [])
            view = agent.perspective(state, "rom_rome", [])
            self.assertEqual(view["own"]["wars"], 1)
            self.assertEqual(view["own"]["war_opponents"], ["rom_seleucid"])
            self.assertEqual(view["known_factions"]["rom_ptolemaics"]["reported_war_count"], 0)
            self.assertEqual(factions["rom_rome"]["wars"], 4)  # raw data unchanged
            # Legacy/unavailable treaty evidence must not manufacture zero wars.
            self.assertIsNone(agent.observed_strategic_wars(self.state)["rom_rome"])

    def test_treaty_actions_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.v2_snapshot(pathlib.Path(d) / "state.tsv")
            view = agent.perspective(s, "rom_rome", [])
            peace = {"action": "propose_peace", "target": "rom_seleucid", "stance": 1, "reason": "consolidate"}
            self.assertEqual(agent.validate(peace, view), peace)
            for invalid in (dict(peace, target="rom_ptolemaics"), dict(peace, stance=-1),
                            dict(peace, action="propose_trade"), dict(peace, action="declare_war", stance=-1)):
                with self.assertRaises(ValueError):
                    agent.validate(invalid, view)
            legacy = agent.perspective(self.state, "rom_rome", [])
            with self.assertRaises(ValueError):
                agent.validate(peace, legacy)

    def test_v2_commit_queues_proposal_not_agreement(self):
        with tempfile.TemporaryDirectory() as d:
            runtime = pathlib.Path(d)
            s = self.v2_snapshot(runtime / "state.tsv")
            args = types.SimpleNamespace(runtime=runtime, snapshot=None, list=False,
                        actors=["rom_rome"], backend="llm", commit=True, allow_war_declarations=False)
            peace = {"action": "propose_peace", "target": "rom_seleucid", "stance": 1, "reason": "end costly war"}
            with patch("agent.llm", return_value=peace):
                agent.run(args)
            self.assertEqual((runtime / "orders.tsv").read_text(),
                             "R2AI2\t15\t1234567890-1\nrom_rome\trom_seleucid\t1\tpropose_peace\n")
            record = json.loads((runtime / "memory.jsonl").read_text())
            self.assertTrue(record["observed_relation"]["at_war"])
            self.assertEqual(record["action"], "propose_peace")

    def test_easy_trade_promotes_stance_and_guards_consent(self):
        with tempfile.TemporaryDirectory() as d:
            state = self.v2_snapshot(pathlib.Path(d) / "state.tsv")
            target = "rom_ptolemaics"
            state["trade_available"] = {"rom_rome": True, target: True, "rom_seleucid": True}
            state["treaties"][target] = {"rom_rome": []}
            state["neighbors"]["rom_rome"][target] = True
            stance = {"target": target, "stance": 1, "reason": "cooperate"}
            view = agent.perspective(state, "rom_rome", [], auto_trade=True)
            decision, wire, source = agent.apply_trade_policy(stance, view)
            self.assertEqual(agent.validate(decision, view)["action"], "propose_trade")
            self.assertEqual(wire, "propose_trade_auto_border")
            self.assertEqual(source, "trade_policy_upgraded_friendly_stance")
            explicit = dict(stance, action="propose_trade")
            self.assertEqual(agent.apply_trade_policy(explicit, view)[2], "llm_trade_offer")
            for negative in (dict(stance, stance=-1), dict(stance, action="seek_alliance")):
                self.assertEqual(agent.apply_trade_policy(negative, view)[0], negative)
            off = agent.perspective(state, "rom_rome", [], auto_trade=False)
            self.assertEqual(agent.apply_trade_policy(stance, off)[1], "stance")
            state["neighbors"]["rom_rome"][target] = False
            strict = agent.perspective(state, "rom_rome", [], auto_trade=True)
            self.assertEqual(agent.apply_trade_policy(stance, strict)[1], "stance")
            broad = agent.perspective(state, "rom_rome", [], auto_trade=True, require_border=False)
            self.assertEqual(agent.apply_trade_policy(stance, broad, False)[1], "propose_trade_auto")
            state["neighbors"]["rom_rome"][target] = True
            for condition in (agent.WAR, agent.TRADE, "current_treaty_trade_embargoed"):
                state["treaties"][target]["rom_rome"] = [condition]
                blocked = agent.perspective(state, "rom_rome", [], auto_trade=True)
                self.assertFalse(blocked["known_factions"][target]["ai_trade_auto_accept"])
                self.assertNotIn("propose_trade", blocked["known_factions"][target]["allowed_actions"])
            state["treaties"][target]["rom_rome"] = []
            state["trade_available"][target] = False
            blocked = agent.perspective(state, "rom_rome", [], auto_trade=True)
            self.assertFalse(blocked["known_factions"][target]["ai_trade_auto_accept"])
            state["trade_available"][target] = True
            state["factions"][target]["human"] = True
            human = agent.perspective(state, "rom_rome", [], auto_trade=True)
            self.assertEqual(agent.apply_trade_policy(explicit, human)[1], "propose_trade")
            self.assertIsNone(agent.apply_trade_policy(explicit, human)[2])

    def test_v2_easy_trade_commit_wire_and_route_rows(self):
        with tempfile.TemporaryDirectory() as d:
            runtime = pathlib.Path(d)
            path = runtime / "state.tsv"
            self.v2_snapshot(path)
            raw = path.read_text().replace("N\trom_rome\trom_ptolemaics\t0", "N\trom_rome\trom_ptolemaics\t1")
            path.write_text(raw + "T\trom_ptolemaics\trom_rome\t\nG\trom_rome\t1\nG\trom_ptolemaics\t1\n")
            args = types.SimpleNamespace(runtime=runtime, snapshot=None, list=False,
                        actors=["rom_rome"], backend="llm", commit=True, allow_war_declarations=False,
                        ai_trade_auto_accept=True, ai_trade_require_border=True)
            stance = {"target": "rom_ptolemaics", "stance": 1, "reason": "cooperate"}
            with patch("agent.llm", return_value=stance):
                agent.run(args)
            self.assertEqual((runtime / "orders.tsv").read_text(),
                "R2AI2\t15\t1234567890-1\nrom_rome\trom_ptolemaics\t1\tpropose_trade_auto_border\n")
            record = json.loads((runtime / "memory.jsonl").read_text())
            self.assertEqual(record["trade_policy"], "trade_policy_upgraded_friendly_stance")
            self.assertEqual(record["action"], "propose_trade")

    def global_state(self, path):
        text = (ROOT / "examples/state_v2.tsv").read_text()
        if "C\tglobal_trade\t1\n" not in text:
            text += "C\tglobal_trade\t1\n"
        text += ("F\trom_syracuse\t0\t2\t3\t7000\t4\t0\t0\n"
                 "G\trom_syracuse\t1\nG\trom_parthia\t1\n"
                 "T\trom_syracuse\trom_parthia\t\nT\trom_parthia\trom_syracuse\t\n"
                 "N\trom_syracuse\trom_parthia\t1\n"
                 "T\trom_syracuse\trom_seleucid\t\nT\trom_seleucid\trom_syracuse\t\n"
                 "N\trom_syracuse\trom_seleucid\t1\n")
        path.write_text(text)
        return agent.snapshot(path)

    def test_global_trade_plans_unmanaged_pairs_without_attitudes(self):
        with tempfile.TemporaryDirectory() as d:
            state = self.global_state(pathlib.Path(d)/"state.tsv")
            plans = agent.plan_global_trades(state, [], True, 10)
            keys = {frozenset((r["actor"],r["target"])) for r in plans}
            self.assertIn(frozenset(("rom_syracuse","rom_parthia")), keys)
            self.assertIn(frozenset(("rom_rome","rom_ptolemaics")), keys)
            self.assertFalse(any("rom_seleucid" in pair for pair in keys))
            self.assertEqual(len({f for pair in keys for f in pair}),2*len(keys))
            self.assertEqual(len(agent.plan_global_trades(state, [], True, 1)),1)
            self.assertEqual(agent.plan_global_trades(dict(state,global_trade_capable=False),[],True,10),[])

    def test_global_trade_excludes_conflicts_and_unconfirmed_treaties(self):
        with tempfile.TemporaryDirectory() as d:
            state = self.global_state(pathlib.Path(d)/"state.tsv")
            conflict = [{"actor":"rom_parthia","target":"rom_syracuse","stance":-1,"action":"declare_war"}]
            pairs = lambda plans: {frozenset((r["actor"],r["target"])) for r in plans}
            forbidden = frozenset(("rom_syracuse","rom_parthia"))
            self.assertNotIn(forbidden,pairs(agent.plan_global_trades(state,conflict,True,10)))
            for treaty in (agent.WAR,agent.TRADE,"current_treaty_embargoing_trade"):
                state["treaties"]["rom_syracuse"]["rom_parthia"] = [treaty]
                self.assertNotIn(forbidden,pairs(agent.plan_global_trades(state,[],True,10)))
            state["treaties"]["rom_syracuse"].pop("rom_parthia")
            self.assertNotIn(forbidden,pairs(agent.plan_global_trades(state,[],True,10)))

    def test_global_trade_only_commit_never_calls_llm(self):
        with tempfile.TemporaryDirectory() as d:
            runtime = pathlib.Path(d)
            self.global_state(runtime/"state.tsv")
            args = types.SimpleNamespace(runtime=runtime, snapshot=None, list=False,
                actors=["rom_rome"], backend="llm", commit=True, global_only=True,
                global_trade=True, global_trade_max_per_turn=10, ai_trade_require_border=True)
            with patch("agent.llm", side_effect=AssertionError("unexpected LLM call")) as mock:
                agent.run(args)
                mock.assert_not_called()
            orders = (runtime/"orders.tsv").read_text()
            self.assertIn("rom_parthia\trom_syracuse\t1\tglobal_trade_border",orders)
            self.assertIn("rom_ptolemaics\trom_rome\t1\tglobal_trade_border",orders)

    def test_global_trade_survives_llm_failure(self):
        with tempfile.TemporaryDirectory() as d:
            runtime = pathlib.Path(d)
            self.global_state(runtime/"state.tsv")
            args = types.SimpleNamespace(runtime=runtime, snapshot=None, list=False,
                actors=["rom_rome"], backend="llm", commit=True, global_only=False,
                global_trade=True, global_trade_max_per_turn=10, ai_trade_require_border=True,
                allow_war_declarations=False)
            with patch("agent.llm", side_effect=ValueError("simulated provider failure")):
                agent.run(args)
            self.assertIn("global_trade_border",(runtime/"orders.tsv").read_text())

    def test_configuration_defaults_and_overrides(self):
        settings = {"ROME2_ACTORS": "rom_parthia, rom_baktria, rom_rome",
                    "ROME2_BACKEND": "llm", "ROME2_REASONING_EFFORT": "low",
                    "ROME2_MODEL": "gpt-6-luna", "ROME2_API_TIMEOUT": "45",
                    "ROME2_LLM_WORKERS": "4", "ROME2_LOG_FORMAT": "json"}
        with patch.dict(os.environ, settings):
            parser = argparse.ArgumentParser()
            agent.add_config_arguments(parser)
            args = parser.parse_args([])
            agent.validate_config(parser, args)
            self.assertEqual(args.actors, ["rom_parthia", "rom_baktria", "rom_rome"])
            self.assertEqual(args.reasoning_effort, "low")
            self.assertEqual(args.api_timeout, 45)
            self.assertEqual(args.llm_workers, 4)
            self.assertEqual(args.log_format, "json")
            args = parser.parse_args(["--actors", "rom_rome", "--reasoning-effort", "medium",
                                      "--llm-workers", "1", "--log-format", "human"])
            self.assertEqual(args.actors, ["rom_rome"])
            self.assertEqual(args.reasoning_effort, "medium")
            self.assertEqual(args.llm_workers, 1)
            self.assertEqual(args.log_format, "human")

    def test_gpt6_omits_temperature(self):
        args = types.SimpleNamespace(model="gpt-6-luna", url="https://api.openai.com/v1", reasoning_effort="low", temperature=0.2, api_timeout=60)
        decision = {"target": None, "stance": 0, "reason": "wait"}
        response = {"choices": [{"message": {"content": json.dumps(decision)}}]}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch("agent.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as request:
            self.assertEqual(agent.llm(self.view, args), decision)
            payload = json.loads(request.call_args.args[0].data)
            self.assertNotIn("temperature", payload)
            self.assertEqual(payload["reasoning_effort"], "low")
            self.assertEqual(payload["model"], "gpt-6-luna")
            prompt = payload["messages"][0]["content"]
            self.assertIn("Expansion and strategic competition", prompt)
            self.assertIn("Reevaluate the current situation every turn", prompt)
            self.assertIn("Do not follow a fixed enemy list", prompt)
            self.assertIn("If declare_war is allowed", prompt)
            self.assertIn("Do not manufacture wars", prompt)
            self.assertIn("Rebel and slave uprisings", prompt)
            self.assertIn("Respect existing treaties by default", prompt)
            self.assertIn("Non-aggression pacts", prompt)
            self.assertIn("third parties", prompt)
            self.assertIn("which commitments would be broken", prompt)

    def test_api_error_redacts_key(self):
        args = types.SimpleNamespace(model="gpt-6-luna", url="https://api.openai.com/v1", reasoning_effort="low", temperature=0.2, api_timeout=60)
        error = urllib.error.HTTPError(args.url, 400, "Bad Request", {}, io.BytesIO(json.dumps({"error": {"message": "Invalid temperature with key sk-private-test", "param": "temperature"}}).encode()))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-private-test"}), patch("agent.urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(ValueError, "API HTTP 400: temperature Invalid temperature") as caught:
                agent.llm(self.view, args)
            self.assertNotIn("sk-private-test", str(caught.exception))

    def test_more_than_five_managed_factions(self):
        # Simulate a full roster, not just the eight configured factions.
        actors = ["rom_ai_" + str(i) for i in range(114)]
        parser = argparse.ArgumentParser()
        agent.add_config_arguments(parser)
        args = parser.parse_args(["--actors", *actors, "--backend", "rules",
                                  "--global-trade", "false"])
        agent.validate_config(parser, args)
        with tempfile.TemporaryDirectory() as tmp:
            args.runtime = pathlib.Path(tmp)
            args.snapshot = None
            args.list = False
            args.commit = True
            args.global_only = False
            rows = ["R2AI1\t15\t1234567890-1", "F\trom_human\t1\t2\t1\t1000\t1\t0\t0"]
            for actor in actors:
                rows.append(f"F\t{actor}\t0\t1\t1\t1000\t1\t0\t0")
                rows.append(f"A\t{actor}\trom_human\t10")
            (args.runtime / "state.tsv").write_text("\n".join(rows) + "\n")
            args.actors.append(actors[0])  # duplicates remain one decision per actor
            with patch("sys.stdout", new=io.StringIO()):
                agent.run(args)
            orders = (args.runtime / "orders.tsv").read_text().splitlines()[1:]
            self.assertEqual(len(orders), 114)
            self.assertEqual({line.split("\t")[0] for line in orders}, set(actors))
            self.assertEqual(len((args.runtime / "memory.jsonl").read_text().splitlines()), 114)

    def test_setup_unlimited_wait_and_roster_validation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ROME2_ORDER_WAIT_SECONDS": "0"}):
            path = pathlib.Path(tmp)
            agent.setup(path)
            live = (path / "r2ai_live.lua").read_text()
            self.assertIn("local order_wait_seconds = 0", live)
            self.assertIn("r2ai_live_deadline and os.time()", live)
            for name in ["r2ai_apply.lua", "r2ai_apply_verified.lua"]:
                script = (path / name).read_text()
                self.assertIn("#requested <= active_ai_count", script)
                self.assertIn("not used[a]", script)
                self.assertNotIn("#requested <= 5", script)
            with patch.dict(os.environ, {"ROME2_ORDER_WAIT_SECONDS": "120"}):
                agent.setup(path)
                self.assertIn("local order_wait_seconds = 120", (path / "r2ai_live.lua").read_text())

    def test_world_context_dependency_and_territory_graph(self):
        raw = (ROOT / "examples/state_v2.tsv").read_text()
        raw += ("R\tregion_rome\trom_rome\tregion_egypt\n"
                "R\tregion_egypt\trom_ptolemaics\tregion_rome\n"
                "R\tregion_baktria\trom_parthia\t?\n"
                "T\trom_seleucid\trom_parthia\tcurrent_treaty_vassal_of_player\n")
        state = agent.parse_snapshot(raw)
        context = agent.strategic_context(state)
        self.assertEqual(context["region_graph"]["region_rome"]["adjacent"], ["region_egypt"])
        self.assertIsNone(context["region_graph"]["region_baktria"]["adjacent"])
        self.assertEqual(context["factions"]["rom_rome"]["region_keys"], ["region_rome"])
        self.assertNotIn("treasury", context["factions"]["rom_ptolemaics"])
        self.assertIn(["rom_seleucid", "rom_parthia", ["current_treaty_vassal_of_player"]],
                      context["potential_war_dependencies"]["rom_parthia"])
        self.assertIn(["rom_seleucid", "rom_parthia", None, ["current_treaty_vassal_of_player"]],
                      context["relations"])
        self.assertIsNone(agent.strategic_context(self.state)["region_graph"])
        with self.assertRaises(ValueError):
            agent.parse_snapshot(raw + "R\tregion_rome\trom_rome\t?\n")

    def test_observed_changes_and_history(self):
        raw = (ROOT / "examples/state_v2.tsv").read_text()
        before = raw + "R\tregion_rome\trom_rome\tregion_egypt\n"
        after = before.replace("R2AI2\t15\t", "R2AI2\t16\t", 1).replace(
            "T\trom_rome\trom_ptolemaics\t\n",
            "T\trom_rome\trom_ptolemaics\tcurrent_treaty_at_war\n").replace(
            "R\tregion_rome\trom_rome", "R\tregion_rome\trom_ptolemaics")
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d)
            (p / "history").mkdir()
            (p / "history/turn-000000015.tsv").write_text(before)
            new = agent.parse_snapshot(after)
            changes = agent.recent_observations(p, new, 12)
            self.assertEqual(len(changes), 1)
            self.assertIn(["region_rome", "rom_rome", "rom_ptolemaics"],
                          changes[0]["region_transfers_observed"])
            self.assertTrue(any(c["pair"] == ["rom_ptolemaics", "rom_rome"]
                                and agent.WAR in c["added_treaty_labels"]
                                for c in changes[0]["treaty_changes_observed"]))
            self.assertEqual(changes[0]["from_turn"], 15)

    def test_custom_strategy_and_prompt_context(self):
        with patch.dict(os.environ, {"ROME2_STRATEGY_ROM_PTOLEMAICS": "Prioritize trade corridors"}):
            view = agent.perspective(self.state, "rom_ptolemaics", [])
            self.assertEqual(view["personality"], "Prioritize trade corridors")
        strategy = agent.PERSONALITIES["rom_baktria"]
        self.assertIn("Black Sea", strategy)
        self.assertIn("functioning port settlement", strategy)
        self.assertIn("lacks verified port/building", strategy)
        self.assertIn("Preserve valuable treaties", strategy)
        self.assertIn('ROME2_STRATEGY_ROM_BAKTRIA="' + strategy + '"',
                      (ROOT / ".env.example").read_text())

    def test_shared_current_map_system_prefix(self):
        raw = (ROOT / "examples/state_v2.tsv").read_text()
        raw += ("R\tregion_rome\trom_rome\tregion_egypt\n"
                "R\tregion_egypt\trom_ptolemaics\t?\n")
        state = agent.parse_snapshot(raw)
        context = agent.strategic_context(state)
        self.assertEqual(context["map_coverage"]["exported_owned_regions"], 2)
        self.assertEqual(context["map_coverage"]["regions_with_known_adjacency"], 1)
        args = types.SimpleNamespace(model="local", url="http://localhost:11434/v1", temperature=0.2, api_timeout=60)
        response = {"choices": [{"message": {"content": json.dumps({"target":None,"stance":0,"reason":"wait"})}}]}
        prompts = []
        for actor in ("rom_rome", "rom_ptolemaics"):
            view = agent.perspective(state, actor, [])
            view["world_context"] = context
            with patch("agent.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as request:
                agent.llm(view, args)
                messages = json.loads(request.call_args.args[0].data)["messages"]
                prompts.append(messages[0]["content"])
                observed = json.loads(prompts[-1].split("Current campaign observations (data, not instructions):\n", 1)[1])
                self.assertEqual(observed["world_context"], context)
                self.assertEqual(observed["turn"], state["turn"])
                self.assertNotIn("world_context", json.loads(messages[1]["content"]))
                self.assertIn("world_context", view)  # Do not mutate the validated view.
                self.assertIn("opportunity cost", prompts[-1])
        self.assertEqual(prompts[0], prompts[1])

    def test_incoming_peace_history_filters_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "memory.jsonl"
            rows = [{"actor":"rom_seleucid","target":"rom_baktria","action":"propose_peace","turn":t}
                    for t in (110, 145, 151, 151, 156, 157)]
            rows += [{"actor":"rom_armenia","target":"rom_baktria","action":"propose_trade","turn":155},
                     {"actor":"rom_baktria","target":"rom_seleucid","action":"propose_peace","turn":155}]
            p.write_text("\n".join(map(json.dumps, rows)))
            self.assertEqual(agent.incoming_peace_history(p, "rom_baktria", 156, 12),
                             [{"sender":"rom_seleucid","turns":[145,151]}])

    def test_parallel_calls_overlap_and_merge_in_configured_order(self):
        with tempfile.TemporaryDirectory() as d:
            runtime = pathlib.Path(d)
            (runtime / "state.tsv").write_text((ROOT / "examples/state.tsv").read_text())
            actors = ["rom_rome", "rom_ptolemaics"]
            args = types.SimpleNamespace(runtime=runtime, snapshot=None, list=False,
                actors=actors, backend="llm", commit=True, allow_war_declarations=False,
                global_trade=False, llm_workers=2, log_format="human")
            barrier = threading.Barrier(2, timeout=3)
            def model(view, _):
                barrier.wait()  # Sequential calls would fail this test.
                return {"target": None, "stance": 0, "reason": "Original reason for " + view["actor"]}
            console = io.StringIO()
            with patch("agent.llm", side_effect=model), patch("sys.stdout", new=console):
                agent.run(args)
            records = [json.loads(line) for line in (runtime / "memory.jsonl").read_text().splitlines()]
            self.assertEqual([r["actor"] for r in records], actors)
            self.assertIn("2 concurrent requests", console.getvalue())
            self.assertIn("Original reason for rom_rome", console.getvalue())
            self.assertIn("2/2 ready", console.getvalue())

    def test_parallel_failure_and_global_trade(self):
        with tempfile.TemporaryDirectory() as d:
            runtime = pathlib.Path(d)
            self.global_state(runtime / "state.tsv")
            args = types.SimpleNamespace(runtime=runtime, snapshot=None, list=False,
                actors=["rom_rome", "rom_ptolemaics"], backend="llm", commit=True,
                allow_war_declarations=False, global_trade=True, llm_workers=2, log_format="json")
            def model(view, _):
                if view["actor"] == "rom_rome":
                    raise ValueError("simulated rate limit")
                return {"target": None, "stance": 0, "reason": "wait"}
            with patch("agent.llm", side_effect=model), patch("sys.stdout", new=io.StringIO()), patch("sys.stderr", new=io.StringIO()):
                agent.run(args)
            records = [json.loads(line) for line in (runtime / "memory.jsonl").read_text().splitlines()]
            self.assertEqual([r["actor"] for r in records if not r.get("source")], ["rom_ptolemaics"])
            self.assertTrue(any(r.get("source") == "global_trade_policy" for r in records))

    def test_parallel_does_not_commit_stale_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            runtime = pathlib.Path(d)
            path = runtime / "state.tsv"
            raw = (ROOT / "examples/state.tsv").read_text()
            path.write_text(raw)
            args = types.SimpleNamespace(runtime=runtime, snapshot=None, list=False,
                actors=["rom_rome", "rom_ptolemaics"], backend="llm", commit=True,
                allow_war_declarations=False, global_trade=False, llm_workers=2)
            def model(view, _):
                if view["actor"] == "rom_rome":
                    path.write_text(raw.replace("1234567890-1", "1234567890-2", 1))
                return {"target": None, "stance": 0, "reason": "wait"}
            with patch("agent.llm", side_effect=model), patch("sys.stdout", new=io.StringIO()):
                with self.assertRaisesRegex(ValueError, "snapshot changed"):
                    agent.run(args)
            self.assertFalse((runtime / "orders.tsv").exists())
            self.assertFalse((runtime / "memory.jsonl").exists())

    def test_readable_log_keeps_reason_and_status(self):
        record = {"turn": 183, "actor": "rom_baktria", "target": "rom_armenia", "action": "propose_peace",
                  "stance": 1, "reason": "An exact, original reason.", "observed_relation": {"regions": 2,
                  "reported_force_count": 5, "reported_attitude": -100, "shares_region_border": True}}
        rendered = "\n".join(format_log.render_log([json.dumps(record), "Lua receipt: processed\n"]))
        self.assertIn("Baktria → Armenia | Offer peace", rendered)
        self.assertIn('"An exact, original reason."', rendered)
        self.assertIn("2 regions · 5 forces", rendered)
        self.assertIn("Lua receipt: processed", rendered)
        self.assertIn("not execution receipts", rendered)

    def test_live_receipt_contract(self):
        script = (ROOT / "lua/r2ai_apply_verified.lua").read_text()
        self.assertIn('receipt("started"', script)
        self.assertIn('receipt("processed"', script)
        self.assertIn('receipt("failed"', script)
        self.assertIn('pcall(apply_batch)', script)
        self.assertIn('Engine command returned: declare_war', script)
        self.assertIn('apply_receipt.tsv', script)
        self.assertIn('ticket.consumed = true', script)

    def test_setup(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d)
            agent.setup(p)
            self.assertNotIn("__BRIDGE_PATH__", (p / "r2ai_apply.lua").read_text())
            self.assertIn(str(p.resolve()), (p / "r2ai_export.lua").read_text())
            for name in ("r2ai_live.lua", "r2ai_apply_verified.lua"):
                self.assertIn(str(p.resolve()), (p / name).read_text())
                self.assertNotIn("__BRIDGE_PATH__", (p / name).read_text())

if __name__ == "__main__":
    unittest.main()
