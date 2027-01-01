#!/usr/bin/env python3
"""Convert saved JSON decision logs to a readable chronicle without changing the source."""
import argparse
import json
import pathlib
import sys

from agent import format_record


def render_log(lines):
    turn = None
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            yield line.rstrip("\n")
            continue
        if not isinstance(record, dict) or not {"turn", "actor", "reason"}.issubset(record):
            yield line.rstrip("\n")
            continue
        if record["turn"] != turn:
            turn = record["turn"]
            yield f"\n=== Turn {turn} | Recorded diplomatic decisions (not execution receipts) ===\n"
        yield format_record(record) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=pathlib.Path, help="Existing console log or memory.jsonl")
    args = parser.parse_args()
    with args.path.open(encoding="utf-8") as source:
        for line in render_log(source):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
