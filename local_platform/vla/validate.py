"""One-shot, isolated native VLA validation. Control plane never imports weights."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import signal
import sys
import time
import traceback


def main():
    parent = os.getppid()
    if sys.platform == "linux":
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise RuntimeError("Cannot install validation parent-death signal")
        if parent != os.getppid():
            raise SystemExit("Parent exited")
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    start = time.monotonic()
    try:
        from .policy import VLAPolicy
        report = VLAPolicy(json.loads(args.config.read_text())).validation_report()
        report.update(validator_pid=os.getpid(), duration_seconds=time.monotonic() - start)
        code = 0
    except Exception as exc:
        traceback.print_exc()
        report = {"valid": False, "error": f"{type(exc).__name__}: {exc}"[-3000:]}
        code = 1
    temporary = args.output.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, allow_nan=False, indent=2))
    temporary.replace(args.output)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
