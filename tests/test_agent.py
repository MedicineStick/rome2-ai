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
import unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import agent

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

    def test_configuration_defaults_and_overrides(self):
        settings = {"ROME2_ACTORS": "rom_parthia, rom_baktria, rom_rome",
                    "ROME2_BACKEND": "llm", "ROME2_REASONING_EFFORT": "low",
                    "ROME2_MODEL": "gpt-6-luna", "ROME2_API_TIMEOUT": "45"}
        with patch.dict(os.environ, settings):
            parser = argparse.ArgumentParser()
            agent.add_config_arguments(parser)
            args = parser.parse_args([])
            agent.validate_config(parser, args)
            self.assertEqual(args.actors, ["rom_parthia", "rom_baktria", "rom_rome"])
            self.assertEqual(args.reasoning_effort, "low")
            self.assertEqual(args.api_timeout, 45)
            args = parser.parse_args(["--actors", "rom_rome", "--reasoning-effort", "medium"])
            self.assertEqual(args.actors, ["rom_rome"])
            self.assertEqual(args.reasoning_effort, "medium")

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

    def test_api_error_redacts_key(self):
        args = types.SimpleNamespace(model="gpt-6-luna", url="https://api.openai.com/v1", reasoning_effort="low", temperature=0.2, api_timeout=60)
        error = urllib.error.HTTPError(args.url, 400, "Bad Request", {}, io.BytesIO(json.dumps({"error": {"message": "Invalid temperature with key sk-private-test", "param": "temperature"}}).encode()))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-private-test"}), patch("agent.urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(ValueError, "API HTTP 400: temperature Invalid temperature") as caught:
                agent.llm(self.view, args)
            self.assertNotIn("sk-private-test", str(caught.exception))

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
