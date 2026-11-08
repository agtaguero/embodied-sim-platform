"""Run a bounded native RoboTwin reference with the independent Pi0.5 worker.

Use the installed RoboTwin interpreter. This development check writes its own
evidence; it does not create a platform evaluation or grant official admission.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.robotwin_execution import reference
from local_platform.robotwin_execution.policy import JsonPolicyProcess, binding_identity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--binding", type=Path, required=True)
    parser.add_argument("--task", default="stack_blocks_two")
    parser.add_argument("--difficulty", choices=("easy", "hard"), required=True)
    parser.add_argument("--episodes", type=int, default=1)
    parser.add_argument("--eval-seed", type=int, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if shutil.which("ffmpeg") is None:
        parser.error("Native video recording requires ffmpeg on PATH; use the shared .runtimes/tools/bin executable")
    binding = json.loads(args.binding.read_text())
    args.output.mkdir(parents=True, exist_ok=False)
    command = [binding["python"], "-u", "-m", "local_platform.robotwin_execution.policy",
               "worker", "--binding", str(args.binding.resolve())]
    with JsonPolicyProcess(command, binding_identity(binding),
                           stderr_path=args.output / "policy.log", startup_timeout=300,
                           timeout=120, bind_parent=True) as policy:
        result = reference.evaluate(args.source, args.task, args.difficulty, policy, args.output,
                                    episodes=args.episodes, eval_seed=args.eval_seed)
        result["final_policy_state"] = policy.export_state()
    result["bridge_sha256"] = hashlib.sha256(Path(reference.__file__).read_bytes()).hexdigest()
    result["model_binding_sha256"] = binding_identity(binding)
    with (args.output / "result.json").open("x") as stream:
        json.dump(result, stream, indent=2, allow_nan=False, default=str)
        stream.write("\n")
    print(json.dumps({key: result[key] for key in
                      ("completed_episodes", "successes", "next_seed", "policy_forwards", "scope")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
