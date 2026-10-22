"""Isolated safetensors validation CLI; no arbitrary imports or pickle loading."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import time

from .policy_adapter import LinearTanhPolicy


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a continuous-control baseline checkpoint")
    parser.add_argument("--weights", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    started = time.monotonic()
    try:
        report = LinearTanhPolicy(args.weights, args.manifest).validation_report()
    except Exception as exc:
        report = {"valid": False, "error": str(exc), "error_type": type(exc).__name__}
    report.update({"validation_seconds": time.monotonic() - started, "validator_pid": os.getpid()})
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    temporary.write_text(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    temporary.replace(output)
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
