"""Dedicated native process; the locked evaluator owns the entire trial loop."""
import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from local_platform.installation_paths import NATIVE_BINDING_PATHS, installation_fields
from local_platform.native.live_progress import EpisodeProgress
from local_platform.native.processes import OwnedProcesses
from local_platform.native.evaluation_warmup import NativeActionGate
from local_platform.native.input_identity import file_identity
from ..robotwin_execution.policy import JsonPolicyProcess, binding_identity
from ..robotwin_execution.reference import evaluate


def run(request, output, lease_fds):
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('sapien')
    output = Path(output).resolve(strict=True)
    binding_path = Path(request["model_binding_path"])
    binding = installation_fields(json.loads(binding_path.read_text()), NATIVE_BINDING_PATHS)
    if binding_identity(binding) != request["model_identity"]:
        raise ValueError("Frozen RoboTwin model binding changed")
    ffmpeg = Path(request["ffmpeg"]["path"])
    if file_identity(ffmpeg) != request["ffmpeg"]["identity"]:
        raise ValueError("Native video encoder changed")
    os.environ["PATH"] = str(ffmpeg.parent) + os.pathsep + os.environ["PATH"]
    for fd in lease_fds:
        os.fstat(fd)
    command = [binding["python"], "-u", "-m", "local_platform.robotwin_execution.policy",
               "worker", "--binding", str(binding_path)]
    if request.get("paired_policy"):
        command = [sys.executable, "-u", "-m", "local_platform.robotwin_execution.paired_stream"]
    config = request["configuration"]
    with OwnedProcesses(output / "policy-processes.json", context=request["ownership"]) as owner:
        with JsonPolicyProcess(command, request["model_identity"], stderr_path=output / "policy.log",
                               timeout=120, startup_timeout=300, pass_fds=lease_fds,
                               process_starting=owner.starting, process_started=owner.started,
                               bind_parent=True, defer_handshake=bool(request.get("paired_policy") and
                                                                    NativeActionGate.from_environment())) as policy:
            (output / "phase.json").write_text('{"phase":"evaluating"}\n')
            forward_evidence = {}
            def record_forward(observation, actions, report):
                from ..robotwin_execution.io import summary
                if not forward_evidence:
                    forward_evidence.update(input=summary(observation), shape=list(actions.shape),
                                            first_action=actions[0].tolist(), forward=report)
                    (output / "first-forward.json").write_text(json.dumps(forward_evidence, allow_nan=False))
            progress = EpisodeProgress(output, (request.get("ownership") or {}).get("run_id"))
            def report_episode(row):
                index = row["episode_index"]
                progress.completed(config["task"], index, row["success"],
                                   video=output / f"episode{index}.mp4", camera="head_camera")

            result = evaluate(request["source"], config["task"], config["difficulty"], policy, output,
                              episodes=config["episodes"], eval_seed=config["eval_seed"],
                              expected_identity=request["native_identity"], on_episode=report_episode,
                              **({"on_forward": record_forward} if request.get("paired_policy") else {}))
            result.update(schema="robotwin-serial-native-result.v1", invocation=config,
                          model_identity=request["model_identity"], request_sha256=request["request_sha256"],
                          final_policy_state=policy.export_state())
    with (output / "native-result.json").open("x") as stream:
        json.dump(result, stream, indent=2, default=str, allow_nan=False)
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--identity", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lease-fd", type=int, action="append", default=[])
    args = parser.parse_args()
    with args.request.open("rb") as stream:
        raw = stream.read(4 * 1024**2 + 1)
    if len(raw) > 4 * 1024**2 or hashlib.sha256(raw).hexdigest() != args.identity:
        raise ValueError("Native invocation request changed or exceeds its budget")
    request = json.loads(raw)
    request["request_sha256"] = args.identity
    run(request, args.output, tuple(args.lease_fd))


if __name__ == "__main__":
    main()
