import pathlib
import struct
import tempfile
import unittest
from unittest.mock import patch as mock_patch

import autoload


def fake_pack(entries, flags=3):
    index = b"".join(struct.pack("<I", len(payload)) + name + b"\0"
                     for name, payload in entries)
    return (autoload.HEADER.pack(b"PFH4", flags, 0, 0, len(entries), len(index), 0)
            + index + b"".join(payload for _, payload in entries))


class AutoloadTests(unittest.TestCase):
    def setUp(self):
        self.data = fake_pack([
            (b"before.bin", b"\x00\x01"),
            (autoload.ENTRY, b"-- synthetic fixture\nevents = triggers.events\nconsul.setup()\n"),
            (b"after.bin", b"\xff\x00\x53"),
        ])
        self.hook = b'print("R2AI test hook")\n'

    def test_reversible_and_idempotent(self):
        modified = autoload.patch(self.data, self.hook)
        self.assertNotEqual(modified, self.data)
        self.assertEqual(autoload.original(modified), self.data)
        self.assertEqual(autoload.patch(modified, self.hook), modified)
        self.assertEqual(autoload.patch(modified, b"-- replacement"),
                         autoload.patch(self.data, b"-- replacement"))
        self.assertTrue(modified.endswith(b"\xff\x00\x53"))

    def test_unknown_or_truncated_layout_refused(self):
        for bad in (self.data[:-1], self.data + b"x",
                    fake_pack([(autoload.ENTRY, b"unknown")]),
                    fake_pack([(autoload.ENTRY, b"consul.setup events = triggers.events")], flags=4),
                    fake_pack([(b"nothing", b"x")])):
            with self.subTest(data=bad), self.assertRaises(ValueError):
                autoload.patch(bad, self.hook)

    def test_partial_markers_refused(self):
        bad = autoload.replace_entry(
            self.data, b"consul.setup events = triggers.events" + autoload.BEGIN)
        with self.assertRaises(ValueError):
            autoload.original(bad)

    def test_install_update_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            pack = root / "test.pack"
            pack.write_bytes(self.data)
            runtime = root / "runtime"
            for action in ("prepare", "install", "install", "restore"):
                with mock_patch.object(autoload.agent, "BRIDGE", root / "bridge"), mock_patch("sys.argv", ["autoload.py", action, "--pack", str(pack),
                                             "--runtime", str(runtime)]):
                    autoload.main()
                if action == "prepare":
                    self.assertEqual(pack.read_bytes(), self.data)
                    self.assertEqual(autoload.original((runtime / "consulscriptum-r2ai.pack").read_bytes()), self.data)
                elif action == "install":
                    self.assertNotEqual(pack.read_bytes(), self.data)
                    self.assertIn(autoload.STABLE_MARKER, pack.read_bytes())
                    self.assertNotIn(str(runtime).encode(), pack.read_bytes())
                    self.assertEqual(autoload.backup_path(pack, self.data).read_bytes(), self.data)
                else:
                    self.assertEqual(pack.read_bytes(), self.data)

    def test_generated_hook_defers_until_human_turn(self):
        # Static contract check; actual event dispatch requires the game.
        root = autoload.agent.ROOT
        hook = (root / "lua/r2ai_autoload.lua").read_text()
        live = (root / "lua/r2ai_live.lua").read_text()
        self.assertIn("events.FirstTickAfterWorldCreated", hook)
        self.assertIn("pcall(dofile", hook)
        self.assertIn("r2ai_autoload_boot = nil", hook)
        self.assertIn("r2ai_live_human = not autoload", live)
        self.assertIn("if not context:faction():is_human() then return end", live)
        self.assertIn("if autoload then", live)


if __name__ == "__main__":
    unittest.main()
