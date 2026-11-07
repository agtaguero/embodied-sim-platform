"""Local installation environment and complete, independent runtime copies."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from scripts.dev.isolate_runtime_environments import (
    build_environment_plan, execute_environment_plan, plan_sha256,
)


def installation_environment(root):
    helper = Path(__file__).resolve().parents[1] / "lib/runtime_paths.sh"
    bootstrap_environment = dict(os.environ)
    # Noninteractive Bash still reads BASH_ENV; do not execute a caller's shell
    # startup file or preload an unrelated library before the helper can run.
    for name in ("BASH_ENV", "ENV", "LD_PRELOAD"):
        bootstrap_environment.pop(name, None)
    try:
        result = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-euc",
             'source "$1"; sim_platform_runtime_paths "$2"; /usr/bin/env -0',
             "generation-installation-environment", str(helper), str(root)],
            env=bootstrap_environment, capture_output=True, check=True, timeout=30,
        )
    except subprocess.CalledProcessError as exc:
        detail = os.fsdecode(exc.stderr or b"").strip()
        raise RuntimeError(f"Unable to prepare installation environment with {helper} "
                           f"(exit {exc.returncode}): {detail}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Unable to prepare installation environment with {helper}: {exc}") from exc
    return dict(os.fsdecode(entry).split("=", 1)
                for entry in result.stdout.split(b"\0") if entry)


def project_uv(root, environment):
    uv = environment.get("UV_BIN") or environment.get("UV") or str(root / ".runtimes/tools/bin/uv")
    if not Path(uv).is_file() or not os.access(uv, os.X_OK):
        raise RuntimeError(f"Project uv is missing: {uv}. Copy an existing executable into "
                           ".runtimes/tools/bin/uv or explicitly set UV_BIN; prepare Python under "
                           ".runtimes/python before setup. No tools are downloaded automatically.")
    return uv


def materialize_runtime(root, target, donor):
    """Copy effective dependencies; never add a sibling site-packages path."""
    plan = build_environment_plan(root, target, None if target.exists() else donor)
    checksum = plan_sha256(plan)
    if not plan["changed"]:
        return {"changed": False, "plan_sha256": checksum}
    records = root / ".local-data/logs/setup"
    records.mkdir(parents=True, exist_ok=True)
    stem = target.name + "-isolation-" + checksum[:16]
    with (records / (stem + ".plan.json")).open("x") as stream:
        json.dump(plan, stream, indent=2); stream.write("\n")
    return execute_environment_plan(plan, checksum, records / (stem + ".jsonl"))
