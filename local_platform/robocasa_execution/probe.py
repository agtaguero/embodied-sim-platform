"""Freeze all selected task runtime metadata without constructing environments.

The fixed worker still checks the actual PandaOmron controller/cameras/split at
construction. This preflight is an identity binding, not native qualification.
It runs in the native Python environment as an explicitly requested subprocess.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .artifacts import EpisodeArtifacts
from .native import inspect_runtime
from .runner import freeze_runtime


def probe_runtime(source_path, tasks, split):
    if (not isinstance(tasks, list) or not 1 <= len(tasks) <= 50
            or any(not isinstance(task, str) or not 1 <= len(task) <= 240 for task in tasks)
            or len(set(tasks)) != len(tasks)):
        raise ValueError("Probe requires one to fifty distinct task IDs")
    source = Path(source_path)
    if not source.is_absolute() or source.resolve(strict=True) != source or not source.is_dir():
        raise ValueError("Native source must be an existing canonical absolute directory")
    os.environ.setdefault("MUJOCO_GL", "egl")  # Same default as native construction.
    identities = {}
    for task in tasks:
        _, _, identity = inspect_runtime(source, task, split)
        identities[task] = identity
    return freeze_runtime(identities, identity_scope="preconstruction")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--split", required=True, choices=("pretrain", "target"))
    parser.add_argument("--task", required=True, action="append")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    result = probe_runtime(args.source, args.task, args.split)
    ref = EpisodeArtifacts(args.output.absolute().parent).write_json(args.output.name, result)
    print(json.dumps({"runtime_sha256": result["sha256"], "task_count": len(result["identities"]),
                      "native_constructed": False, "reference": ref}), flush=True)


if __name__ == "__main__":
    main()
