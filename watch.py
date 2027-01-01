#!/usr/bin/env python3
"""Watch live Rome II snapshots and queue validated decisions once per turn."""
import argparse
import fcntl
import os
import signal
import subprocess
import sys
import time

import agent


def stop_watcher(root):
    """Signal only the PID recorded by an active lock holder, not a stale PID."""
    try:
        lock = (root / "watch.lock").open("r")
    except FileNotFoundError:
        print("No watcher running.")
        return 0
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print("No watcher running.")
            return 0
        except BlockingIOError:
            pid = int(lock.read().strip())
            if pid <= 1:
                raise ValueError("Invalid watcher PID")
            os.kill(pid, signal.SIGTERM)
            for _ in range(100):
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    print(f"Stopped watcher {pid}.")
                    return 0
                except BlockingIOError:
                    time.sleep(0.1)
            print("Watcher did not release lock within 10 seconds.", file=sys.stderr)
            return 1


def relay_orders(root, bridge, state):
    """Only relay orders for the current, still-live snapshot."""
    orders = (root / "orders.tsv").read_text(encoding="utf-8")
    expected = f"{state['version']}\t{state['turn']}\t{state['token']}"
    if not orders.splitlines() or orders.splitlines()[0] != expected:
        raise ValueError("Planner returned orders for the wrong snapshot")
    if agent.snapshot(bridge / "state.tsv") != state:
        print("Campaign changed during planning; discarding outdated orders.", flush=True)
        return False
    agent.atomic(bridge / "orders.tsv", orders)
    print(f"Orders relayed for turn {state['turn']}; awaiting Lua execution receipt.", flush=True)
    return True


def report_receipt(bridge, previous):
    """Report game-side acknowledgement once, with the exact turn/token."""
    try:
        raw = (bridge / "apply_receipt.tsv").read_text(encoding="utf-8").strip()
    except OSError:
        return previous
    if raw == previous:
        return previous
    fields = raw.split("\t", 4)
    if len(fields) == 5 and fields[0] in {"R2AI1", "R2AI2"} and fields[3] in {"started", "processed", "failed"}:
        _, turn, token, status, detail = fields
        print(f"Lua receipt turn {turn} ({token}): {status.upper()} — {detail}", flush=True)
        return raw
    return previous


def main():
    agent.load_env()
    p = argparse.ArgumentParser(description=__doc__)
    agent.add_config_arguments(p)
    p.add_argument("--poll-seconds", type=agent.positive_float, default=os.environ.get("ROME2_POLL_SECONDS", "2"))
    p.add_argument("--retry-seconds", type=agent.positive_float, default=os.environ.get("ROME2_RETRY_SECONDS", "30"))
    p.add_argument("--max-attempts", type=agent.positive_int, default=os.environ.get("ROME2_MAX_ATTEMPTS", "3"))
    p.add_argument("--legacy", action="store_true", help="Use old per-runtime bridge/lock (for migration)")
    p.add_argument("--stop", action="store_true", help="Stop the watcher holding the runtime lock")
    args = p.parse_args()
    agent.validate_config(p, args)
    base = args.runtime.resolve()
    bridge = base if args.legacy else agent.BRIDGE
    if args.stop:
        try:
            return stop_watcher(bridge)
        except PermissionError:
            p.exit(1, "Cannot signal watcher from this environment; stop it in your terminal.\n")
    if not args.actors and not args.global_trade:
        p.error("Set ROME2_ACTORS or enable global trade")
    bridge.mkdir(parents=True, exist_ok=True)
    root = None
    active_id = None
    # Prevent duplicate planners writing to the same bridge.
    with (bridge / "watch.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            p.exit(1, "Another watcher is already running for this runtime.\n")
        lock.seek(0)
        lock.truncate()
        lock.write(str(os.getpid()) + "\n")
        lock.flush()
        # Updates to generated scripts need no new pack installation.
        if not args.legacy:
            agent.setup(bridge)
        seen = None
        last_receipt = None
        latest_turn = None
        last_exported_turn = None
        attempts = 0
        next_retry = 0.0
        print("Watching", bridge, "campaign base:", base, "mode:", args.campaign_mode, "backend:", args.backend,
              "model:", args.model if args.backend == "llm" else "n/a",
              "reasoning:", args.reasoning_effort, "LLM workers:", args.llm_workers, "log:", args.log_format, "actors:", ", ".join(args.actors or []), flush=True)
        while True:
            last_receipt = report_receipt(bridge, last_receipt)
            try:
                live = bridge / "state.tsv"
                raw = live.read_text(encoding="utf-8")
                state = agent.parse_snapshot(raw)
                destination = base if args.legacy else agent.campaign_path(base, state, args.campaign_mode)
                identity = state.get("campaign_id")
                if destination != root or identity != active_id:
                    if not args.legacy:
                        agent.bind_campaign(destination, state)
                    root, active_id = destination, identity
                    seen = latest_turn = last_exported_turn = None
                    print("Active campaign:", identity or "legacy", "folder:", root, flush=True)
                token = state["token"]
                if token != seen:
                    if not args.legacy:
                        agent.atomic(root / "state.tsv", raw)
                    seen = token
                    if last_exported_turn is not None:
                        if state["turn"] > last_exported_turn + 1:
                            print(f"Snapshot gap: turns {last_exported_turn + 1}–{state['turn'] - 1} not exported; check Lua lifecycle.log.", flush=True)
                        elif state["turn"] < last_exported_turn:
                            print("Snapshot turn moved backward; save reload or campaign switch detected.", flush=True)
                    last_exported_turn = state["turn"]
                    attempts = 0
                    next_retry = 0.0
                    if state["turn"] == latest_turn:
                        print("Repeated turn export; no new orders.", flush=True)
                    elif latest_turn is None:
                        # A restart must not replay an already queued turn.
                        try:
                            header = (root / "orders.tsv").read_text().splitlines()[0].split("\t")
                            if len(header) >= 2 and header[0] in {"R2AI1", "R2AI2"} and header[1] == str(state["turn"]):
                                if not args.legacy and len(header) == 3 and header[2] == token:
                                    # Recover from a process restart between archive and relay.
                                    relay_orders(root, bridge, state)
                                latest_turn = state["turn"]
                                print("Current turn already has queued orders; waiting for next turn.", flush=True)
                        except (OSError, IndexError):
                            pass
                if state["turn"] != latest_turn and attempts < args.max_attempts and time.monotonic() >= next_retry:
                    actors = [a for a in (args.actors or [])
                        if a in state["factions"]
                        and not state["factions"][a]["human"]
                        and state["factions"][a]["regions"] > 0]
                    if actors or (args.global_trade and state.get("global_trade_capable")):
                        selector = ["--actors", *actors] if actors else ["--global-only"]
                        cmd = [sys.executable, "-u", str(agent.ROOT / "agent.py"),
                            "--runtime", str(root), *selector,
                            "--backend", args.backend, "--model", args.model,
                            "--url", args.url, "--reasoning-effort", args.reasoning_effort,
                            "--api-timeout", str(args.api_timeout), "--temperature", str(args.temperature),
                            "--llm-workers", str(args.llm_workers), "--log-format", args.log_format,
                            "--allow-war-declarations", str(args.allow_war_declarations).lower(),
                            "--ai-trade-auto-accept", str(args.ai_trade_auto_accept).lower(),
                            "--ai-trade-require-border", str(args.ai_trade_require_border).lower(),
                            "--global-trade", str(args.global_trade).lower(),
                            "--global-trade-max-per-turn", str(args.global_trade_max_per_turn), "--commit"]
                        if not args.legacy:
                            cmd.extend(["--live-source", str(live)])
                        attempts += 1
                        print("Planning turn", state["turn"], "attempt", attempts, flush=True)
                        result = subprocess.run(cmd, check=False)
                        if result.returncode == 0:
                            if not args.legacy:
                                relay_orders(root, bridge, state)
                            latest_turn = state["turn"]
                        elif attempts < args.max_attempts:
                            next_retry = time.monotonic() + args.retry_seconds
                            print(f"Planning failed; retrying in {args.retry_seconds:g} seconds if snapshot is unchanged.", flush=True)
                        else:
                            print(f"Planning failed after {args.max_attempts} attempts; waiting for next export.", flush=True)
                    else:
                        latest_turn = state["turn"]
                        print("No active AI actors.", flush=True)
            except (OSError, ValueError) as exc:
                print("Waiting for a valid snapshot:", exc, flush=True)
            time.sleep(args.poll_seconds)


def handle_sigterm(signum, frame):
    # Interrupt subprocess.run as well, so a stopped watcher cannot leave an
    # inference child running and writing orders after a replacement starts.
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, handle_sigterm)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped.")
