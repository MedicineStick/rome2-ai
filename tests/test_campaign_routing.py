import pathlib
import tempfile
import unittest
from unittest.mock import patch

import agent
import watch

ROOT = pathlib.Path(__file__).resolve().parents[1]


def raw(identity, token="1234567890-1", turn=15):
    data = (ROOT / "examples/state_v2.tsv").read_text()
    _, _, payload = data.partition("\n")
    return f"R2AI2\t{turn}\t{token}\nC\tcampaign_id\t{identity}\n" + payload


class RoutingTests(unittest.TestCase):
    def test_same_faction_different_campaigns_and_reload(self):
        a = agent.parse_snapshot(raw("100-abcdef-123"))
        b = agent.parse_snapshot(raw("100-deadbeef-456"))
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            pa = agent.campaign_path(base, a)
            pb = agent.campaign_path(base, b)
            self.assertNotEqual(pa, pb)
            self.assertEqual(pa, agent.campaign_path(base, agent.parse_snapshot(raw("100-abcdef-123", "1234567890-2"))))
            agent.bind_campaign(pa, a)
            agent.bind_campaign(pa, a)
            with self.assertRaises(ValueError):
                agent.bind_campaign(pa, b)
            self.assertEqual(agent.campaign_path(base, a, "manual"), base.resolve())

    def test_bad_or_missing_identity(self):
        for identity in ("../foreign", "1234-xyz-0", "1234-ab-9/10"):
            with self.assertRaises(ValueError):
                agent.parse_snapshot(raw(identity))
        with self.assertRaises(ValueError):
            agent.campaign_path(pathlib.Path("/tmp"), agent.snapshot(ROOT / "examples/state_v2.tsv"))
        with self.assertRaises(ValueError):
            agent.parse_snapshot(raw("100-abcdef-1") + "C\tcampaign_id\t100-abcdef-1\n")

    def test_relay_refuses_stale_campaign(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            root, bridge = base / "campaign", base / "bridge"
            root.mkdir()
            bridge.mkdir()
            a = raw("100-abcdef-1")
            state = agent.parse_snapshot(a)
            orders = "R2AI2\t15\t1234567890-1\n"
            (root / "orders.tsv").write_text(orders)
            (bridge / "state.tsv").write_text(raw("100-deadbeef-2"))
            self.assertFalse(watch.relay_orders(root, bridge, state))
            self.assertFalse((bridge / "orders.tsv").exists())
            (bridge / "state.tsv").write_text(a)
            self.assertTrue(watch.relay_orders(root, bridge, state))
            self.assertEqual((bridge / "orders.tsv").read_text(), orders)

    def test_receipt_reports_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = pathlib.Path(tmp)
            self.assertIsNone(watch.report_receipt(bridge, None))
            path = bridge / "apply_receipt.tsv"
            path.write_text("R2AI2\t15\t1234567890-1\tprocessed\tengine calls returned\n")
            with patch("builtins.print") as report:
                prev = watch.report_receipt(bridge, None)
                self.assertIn("PROCESSED", report.call_args.args[0])
                self.assertEqual(watch.report_receipt(bridge, prev), prev)
                self.assertEqual(report.call_count, 1)
                path.write_text("R2AI2\t16\t1234567891-2\tfailed\tTreaty status changed\n")
                self.assertNotEqual(watch.report_receipt(bridge, prev), prev)
                self.assertIn("FAILED", report.call_args.args[0])
                self.assertEqual(report.call_count, 2)

    def test_single_watcher_switches_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp) / "campaigns"
            bridge = pathlib.Path(tmp) / "bridge"
            bridge.mkdir()
            a = raw("100-abcdef-1")
            b = raw("100-deadbeef-2", "1234567890-2")
            a_reloaded = raw("100-abcdef-1", "1234567890-3")
            (bridge / "state.tsv").write_text(a)
            inputs = iter([b, a_reloaded])
            planned = []

            def sleep(_):
                export = next(inputs, None)
                if export is None:
                    raise KeyboardInterrupt
                (bridge / "state.tsv").write_text(export)

            def plan(cmd, check=False):
                from types import SimpleNamespace
                dest = pathlib.Path(cmd[cmd.index("--runtime") + 1])
                state = agent.snapshot(dest / "state.tsv")
                planned.append(dest)
                (dest / "orders.tsv").write_text(f"R2AI2\t{state['turn']}\t{state['token']}\n")
                (dest / "memory.jsonl").write_text(state["campaign_id"] + "\n")
                return SimpleNamespace(returncode=0)

            with patch.object(agent, "BRIDGE", bridge), patch.object(agent, "load_env"), \
                    patch("sys.argv", ["watch.py", "--runtime", str(base), "--campaign-mode", "auto",
                                       "--backend", "rules", "--actors", "rom_rome"]), \
                    patch.object(watch.time, "sleep", side_effect=sleep), \
                    patch.object(watch.subprocess, "run", side_effect=plan):
                with self.assertRaises(KeyboardInterrupt):
                    watch.main()

            self.assertEqual(len(planned), 2)
            self.assertNotEqual(planned[0], planned[1])
            self.assertEqual((planned[0] / "memory.jsonl").read_text(), "100-abcdef-1\n")
            self.assertEqual((planned[1] / "memory.jsonl").read_text(), "100-deadbeef-2\n")
            self.assertEqual(agent.snapshot(planned[0] / "state.tsv")["token"], "1234567890-3")
            self.assertEqual(watch.stop_watcher(bridge), 0)
