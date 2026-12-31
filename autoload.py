#!/usr/bin/env python3
"""Reversibly append the original R2AI startup hook to a local Consul PFH4 pack."""
import argparse
import hashlib
import os
from pathlib import Path
import stat
import struct
import tempfile

import agent

HEADER = struct.Struct("<4s6I")
ENTRY = b"lua_scripts\\all_scripted.lua"
BEGIN = b"\n-- R2AI AUTOLOAD BEGIN\n"
END = b"\n-- R2AI AUTOLOAD END\n"
STABLE_MARKER = b"-- R2AI stable campaign dispatcher v1"
DEFAULT_PACK = Path.home() / "Library/Application Support/Steam/steamapps/workshop/content/214950/3435375001/consulscriptum.pack"


def locate(data):
    """Accept only the uncompressed, dependency-free PFH4 layout tested locally."""
    if len(data) < HEADER.size:
        raise ValueError("Truncated pack")
    magic, flags, dependencies, dep_size, count, index_size, _ = HEADER.unpack_from(data)
    if (magic, flags, dependencies, dep_size) != (b"PFH4", 3, 0, 0):
        raise ValueError("Unsupported pack layout; refusing modification")
    end_index = HEADER.size + index_size
    if end_index > len(data) or count > index_size // 5:
        raise ValueError("Invalid pack index")
    pos, offset, found = HEADER.size, end_index, []
    for _ in range(count):
        if pos + 5 > end_index:
            raise ValueError("Truncated file entry")
        size = struct.unpack_from("<I", data, pos)[0]
        end_name = data.find(b"\0", pos + 4, end_index)
        if end_name < 0 or end_name == pos + 4 or offset + size > len(data):
            raise ValueError("Invalid file entry")
        if data[pos + 4:end_name] == ENTRY:
            found.append((pos, offset, size))
        offset += size
        pos = end_name + 1
    if pos != end_index or offset != len(data) or len(found) != 1:
        raise ValueError("Unexpected pack index or missing unique campaign entry")
    index, start, size = found[0]
    entry = data[start:start + size]
    if b"consul.setup" not in entry or b"events = triggers.events" not in entry:
        raise ValueError("Unexpected Consul startup script; refusing modification")
    return index, start, size


def replace_entry(data, entry):
    index, start, size = locate(data)
    return data[:index] + struct.pack("<I", len(entry)) + data[index + 4:start] + entry + data[start + size:]


def original(data):
    _, start, size = locate(data)
    entry = data[start:start + size]
    if BEGIN not in entry and END not in entry:
        return data
    if entry.count(BEGIN) != 1 or entry.count(END) != 1 or not entry.endswith(END):
        raise ValueError("Unrecognized existing R2AI hook; refusing modification")
    return replace_entry(data, entry.split(BEGIN, 1)[0])


def patch(data, hook):
    data = original(data)
    _, start, size = locate(data)
    if BEGIN in hook or END in hook:
        raise ValueError("Unexpected marker inside hook")
    return replace_entry(data, data[start:start + size] + BEGIN + hook.rstrip(b"\n") + END)


def atomic_bytes(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def backup_path(path, data):
    return path.with_name(path.name + ".r2ai-original." + hashlib.sha256(data).hexdigest()[:16])


def main():
    agent.load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "install", "status", "restore"])
    parser.add_argument("--pack", type=Path, default=Path(os.environ.get("ROME2_CONSUL_PACK", str(DEFAULT_PACK))))
    parser.add_argument("--runtime", type=Path, default=agent.ROOT / os.environ.get("ROME2_RUNTIME", "runtime"))
    args = parser.parse_args()
    path = args.pack.expanduser().resolve()
    try:
        data = path.read_bytes()
        clean = original(data)
        backup = backup_path(path, clean)
        mode = stat.S_IMODE(path.stat().st_mode)
        if args.action == "status":
            print("Autoload installed." if data != clean else "Autoload not installed.")
            if data != clean:
                print("Stable campaign dispatcher:" , "installed" if STABLE_MARKER in data else "upgrade required")
            print("Pack:", path)
            print("Matching backup:", backup if backup.exists() else "none")
        elif args.action == "restore":
            if data == clean:
                print("No R2AI hook installed.")
            elif not backup.exists() or backup.read_bytes() != clean:
                raise ValueError("Matching original backup missing or altered; refusing restoration")
            else:
                atomic_bytes(path, clean, mode)
                print("Restored original pack:", path)
        else:
            agent.setup(agent.BRIDGE)
            # The pack never embeds a campaign data directory or the hook
            # implementation. Future code updates need only regenerate scripts.
            quoted = '"' + str(agent.BRIDGE.resolve()).replace("\\", "\\\\").replace('"', '\\"') + '"'
            hook = STABLE_MARKER + b"\n" + (
                "do local root = " + quoted + "\n"
                "   local ok, err = pcall(dofile, root .. '/r2ai_autoload.lua')\n"
                "   if not ok then pcall(function() consul.console.write('R2AI boot failed: ' .. tostring(err)) end) end\n"
                "end\n").encode("utf-8")
            result = patch(data, hook)
            if original(result) != clean:
                raise ValueError("Patch round-trip verification failed")
            if args.action == "prepare":
                output = args.runtime / "consulscriptum-r2ai.pack"
                if output.resolve() == path:
                    raise ValueError("Preparation must not overwrite source pack")
                atomic_bytes(output, result)
                print("Prepared and verified:", output)
            else:
                if backup.exists():
                    if backup.read_bytes() != clean:
                        raise ValueError("Original backup mismatch; refusing modification")
                else:
                    atomic_bytes(backup, clean, mode)
                if result != data:
                    atomic_bytes(path, result, mode)
                print("Installed autoload hook:", path)
                print("Original backup:", backup)
                print("Start the game; the bridge resumes at the next human turn.")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Autoload stopped: {exc}\n")


if __name__ == "__main__":
    main()
