"""Compare original OctoInference with the actual independent platform worker.

Replays retained native camera inputs; this is policy/interface validation, not
a closed-loop evaluation or a benchmark score. Each path starts a fresh policy
interpreter. No inference warmup, numeric tolerance or retry is introduced.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import numpy as np

from local_platform.native.policy_rpc import Client, NativePolicy, decode, encode
from local_platform.native.processes import OwnedProcesses


def save(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def inputs(directories):
    result = []
    for directory in directories:
        directory = directory.resolve(strict=True)
        report_path, image_path = directory / "report.json", directory / "native-camera.npy"
        report = json.loads(report_path.read_text())
        image = np.load(image_path, allow_pickle=False)
        if (report["stage"] != "NATIVE_FIRST_FRAME_ONLY_NO_ACTION_OR_MODEL"
                or image.dtype != np.uint8 or image.shape != (480, 640, 3)
                or report["shape"] != list(image.shape) or report["dtype"] != str(image.dtype)
                or report["camera"] != "3rd_view_camera" or not report["instruction"]):
            raise ValueError(f"Expected a retained native Bridge camera and instruction: {directory}")
        result.append({"directory": str(directory), "task": report["task"],
                       "instruction": report["instruction"],
                       "report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
                       "image_sha256": hashlib.sha256(image_path.read_bytes()).hexdigest()})
    return result


def sequence(policy, manifest):
    outputs = []
    for item in manifest:
        image = np.load(Path(item["directory"]) / "native-camera.npy", allow_pickle=False)
        for step in range(3):
            # Exercise the second history frame, then a new episode. Native
            # reset clears history/ensembling but must not rewind the RNG.
            if step in (0, 2):
                policy.reset(item["instruction"])
            started = time.monotonic()
            raw, action = policy.step(image, item["instruction"])
            expected = ({"world_vector": 3, "rotation_delta": 3, "open_gripper": 1},
                        {"world_vector": 3, "rot_axangle": 3, "gripper": 1, "terminate_episode": 1})
            for value, schema in zip((raw, action), expected):
                if set(value) != set(schema):
                    raise ValueError("Native Octo action fields differ")
                for key, size in schema.items():
                    array = value[key]
                    if (not isinstance(array, np.ndarray) or array.shape != (size,)
                            or not np.isfinite(array).all()):
                        raise ValueError(f"Invalid native action array: {key}")
            outputs.append({"task": item["task"], "step": step, "reset": step in (0, 2),
                            "seconds": time.monotonic() - started, "output": encode([raw, action])})
            print(json.dumps({key: outputs[-1][key] for key in ("task", "step", "seconds")}), flush=True)
    return outputs


def direct(args, manifest):
    from local_platform.native.allocated_resources import configure_worker
    if configure_worker() is None:
        raise RuntimeError('Direct policy validation requires its coordinator GPU lease')
    from local_platform.vla.octo import load_policy

    policy = load_policy(ROOT, args.checkpoint, init_rng=args.seed)
    import jax
    if jax.default_backend() != "gpu":
        raise RuntimeError("This validation requires the installed GPU policy runtime")
    initial_rng = policy.rng.tolist()
    outputs = sequence(policy, manifest)
    return {"inputs": manifest, "initial_rng": initial_rng, "outputs": outputs,
            "devices": [str(device) for device in jax.devices()]}


def compare(left, right):
    differences = []
    if len(left) != len(right):
        raise ValueError("Direct and worker call counts differ")
    for index, (a, b) in enumerate(zip(left, right)):
        if any(a[key] != b[key] for key in ("task", "step", "reset")):
            raise ValueError("Direct and worker call order differs")
        for kind, (x, y) in enumerate(zip(decode(a["output"]), decode(b["output"]))):
            for key in x:
                if x[key].dtype != y[key].dtype or not np.array_equal(x[key], y[key]):
                    differences.append({"call": index, "kind": "raw" if kind == 0 else "processed",
                        "field": key, "direct_dtype": str(x[key].dtype), "worker_dtype": str(y[key].dtype),
                        "max_absolute_difference": float(np.max(np.abs(x[key] - y[key])))})
    return differences


def validate(args, manifest):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    from scripts.validation.resource_pool import diagnostic_lease
    with diagnostic_lease(output/'capacity', 'octo_transport', mode='gpu', gpu=args.gpu,
                          cpu_threads=args.cpu_threads) as lease:
        return _validate(args, manifest, output, lease)


def _validate(args, manifest, output, lease):
    save(output / "inputs.json", manifest)
    environment = lease.child_environment({**os.environ, "PYTHONNOUSERSITE": "1",
                   "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"})
    python = str(ROOT / ".runtimes/envs/policy-octo/bin/python")
    command = [python, str(Path(__file__).resolve()), "--direct", "--checkpoint", args.checkpoint,
               "--seed", str(args.seed), "--output", str(output / "direct.json")]
    for item in manifest:
        command += ["--input-directory", item["directory"]]
    with OwnedProcesses(output / "direct-processes.json") as owner, (output / "direct.log").open("x") as log:
        process = owner.start(command, cwd=ROOT, env=environment, stdout=log, pass_fds=lease.pass_fds)
        if process.wait(timeout=900) != 0:
            raise RuntimeError("Direct policy failed; see direct.log")
    reference = json.loads((output / "direct.json").read_text())
    if reference["inputs"] != manifest:
        raise ValueError("Direct inputs changed after the coordinator read them")

    config = {"schema": "simpler-octo-worker.v1", "checkpoint_id": args.checkpoint,
              "init_rng": args.seed, "policy_setup": "widowx_bridge"}
    save(output / "policy-config.json", config)
    identity = hashlib.sha256((output / "policy-config.json").read_bytes()).hexdigest()
    ready_path = output / "policy-ready.json"
    with tempfile.TemporaryDirectory(prefix="octo-check-") as temporary:
        endpoint = Path(temporary) / "policy.sock"
        command = [python, "-u", "-m", "local_platform.vla.octo_worker", "--config", str(output / "policy-config.json"),
                   "--identity", identity, "--socket", str(endpoint), "--ready", str(ready_path)]
        with OwnedProcesses(output / "worker-processes.json") as owner, (output / "worker.log").open("x") as log:
            process = owner.start(command, cwd=ROOT, env=environment, stdout=log, pass_fds=lease.pass_fds)
            deadline = time.monotonic() + 600
            while not ready_path.exists():
                if process.poll() is not None:
                    raise RuntimeError("Platform policy worker failed before readiness; see worker.log")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Platform policy worker startup exceeded 600 seconds")
                time.sleep(.1)
            ready = json.loads(ready_path.read_text())
            if (ready["pid"] != process.pid or ready["identity"] != identity
                    or ready["socket"] != str(endpoint)
                    or ready["initial_native_rng"] != reference["initial_rng"]):
                raise ValueError("Worker readiness or initial RNG differs")
            if inputs(args.input_directory) != manifest:
                raise ValueError("Retained camera inputs changed before worker calls")
            client = Client(endpoint, identity)
            try:
                actual = sequence(NativePolicy(client), manifest)
            finally:
                client.close()
            if process.wait(timeout=30) != 0:
                raise RuntimeError("Platform policy worker exited unsuccessfully")
    save(output / "worker.json", {"inputs": manifest, "outputs": actual})
    differences = compare(reference["outputs"], actual)
    summary = {"status": "policy_transport_passed" if not differences else "cross_process_output_mismatch",
        "checkpoint": args.checkpoint, "seed": args.seed, "calls_per_path": len(actual),
        "input_scope": "retained_native_first_frames_repeated_for_policy_history_and_reset",
        "native_execution_validated": False, "official_score_comparable": False,
        "differences": differences, "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "implementation": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
            "config/runtime-specs/policy-octo/source.json", "config/runtime-specs/policy-octo/requirements.lock",
            "local_platform/vla/octo.py", "local_platform/vla/octo_worker.py", "local_platform/native/policy_rpc.py")},
        "files": {name: hashlib.sha256((output / name).read_bytes()).hexdigest()
                  for name in ("inputs.json", "direct.json", "worker.json", "policy-config.json", "policy-ready.json")}}
    save(output / "summary.json", summary)
    if differences:
        raise AssertionError("Direct and worker outputs differ; see summary.json (no tolerance applied)")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", choices=("octo-small", "octo-base"), required=True)
    parser.add_argument("--input-directory", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--gpu",help="Optional visible GPU index or UUID; default selects from the pool")
    parser.add_argument("--cpu-threads",type=int,help="Optional per-task CPU budget; default follows the pool")
    parser.add_argument("--direct", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 0 <= args.seed < 2**32:
        parser.error("--seed must be a uint32 policy RNG seed")
    manifest = inputs(args.input_directory)
    if args.direct:
        save(args.output, direct(args, manifest))
    else:
        print(json.dumps(validate(args, manifest), indent=2))
