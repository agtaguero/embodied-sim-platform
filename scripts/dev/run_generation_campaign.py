#!/usr/bin/env python3
"""Preview or execute a bounded campaign against configured platform nodes."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from local_platform.generation_control.campaign import Coordinator, preflight, state_lock


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--state", type=Path, help="Durable local JSON state; required for --apply/--cancel")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--apply", action="store_true")
    operation.add_argument("--cancel", action="store_true")
    parser.add_argument("--poll-seconds", type=float, default=3)
    parser.add_argument("--max-seconds", type=int, default=3600)
    args = parser.parse_args(argv)
    if not 0.1 <= args.poll_seconds <= 60 or not 1 <= args.max_seconds <= 604800:
        parser.error("Poll interval must be 0.1–60s and coordinator duration 1–604800s")
    config = json.loads(args.config.read_text())
    if not args.apply and not args.cancel:
        report = preflight(config)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ready"] else 1
    if not args.state:
        parser.error("--state is required")
    if args.cancel and not args.state.is_file():
        parser.error("Cannot cancel a campaign without existing state")
    with state_lock(args.state):
        coordinator = Coordinator(config, args.state)
        if args.cancel:
            print(json.dumps(coordinator.cancel(), ensure_ascii=False))
            return 0 if coordinator.summary()["finished"] else 2
        deadline = time.monotonic() + args.max_seconds
        while time.monotonic() < deadline:
            summary = coordinator.tick()
            print(json.dumps(summary, ensure_ascii=False), flush=True)
            if summary["finished"]:
                return 0 if summary["all_succeeded"] else 1
            time.sleep(min(args.poll_seconds, max(0, deadline - time.monotonic())))
        print("Coordinator paused at its time limit; resume with the same config/state. Node jobs keep their frozen budgets.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
