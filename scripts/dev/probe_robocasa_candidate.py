"""Feed this probe to the isolated RoboCasa image's Python on stdin after GPU allocation.

The caller owns the GPU, timeout, network isolation and read-only mounts. This smoke
test never publishes a result or grants evaluation or release eligibility.
"""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import signal
import sys
import time


TASKS = ("CloseBlenderLid", "OpenDrawer", "ArrangeBreadBasket")
SEED = 7
PROTOCOL = "robocasa-pretrain-default.v4"


def event(stage, **fields):
    print("RESULT " + json.dumps(dict(stage=stage, **fields), sort_keys=True, allow_nan=False), flush=True)


def bind_device():
    from local_platform.native import allocated_resources as resources, cpu_resources

    if (os.environ.get("SIM_PLATFORM_CONTAINER_GPU_COUNT") != "1"
            or cpu_resources.assigned_cpu_threads() > cpu_resources.available_slots()):
        raise ValueError("Expected one allocated GPU and a CPU budget within the container quota")
    # Use the worker's CUDA and EGL UUID checks before importing the simulator.
    resources.configure_worker("egl")


def check_mounts(project, paths):
    for path in (project, *(project / relative for relative in paths)):
        if path.resolve(strict=True) != path or not os.statvfs(path).f_flag & os.ST_RDONLY:
            raise ValueError("RoboCasa probe requires read-only, direct asset and application mounts")


def assets(project, full):
    from local_platform import robocasa_assets
    from local_platform.robocasa_execution import reference

    check_mounts(project, (robocasa_assets.MANIFEST, *robocasa_assets.TREES.values()))
    result = reference.asset_identity(project, verify_assets=full)
    if result["assets_verified"] is not full:
        raise ValueError("Unexpected RoboCasa asset verification scope")
    return {k: result[k] for k in ("manifest_sha256", "file_count", "size_bytes", "content_digest", "assets_verified")}


def frame(raw):
    from local_platform.robocasa_execution import io

    data = io.summary(io.observation(raw))
    images = {name: info["sha256"] for name, info in data["images"].items()}
    if len(set(images.values())) != 3 or any(raw[name].min() == raw[name].max() for name in io.CAMERAS):
        raise ValueError("Unexpected blank or duplicate camera frames")
    # The upstream Box is narrower than actual world coordinates. Report the discrepancy
    # separately from validating the unchanged float32 state supplied to the policy.
    base = raw["state.base_position"]
    return {"images": images, "state": sha256(json.dumps(data["state"], allow_nan=False).encode()).hexdigest(),
            "base_outside_unit_box": bool((base < -1).any() or (base > 1).any())}


def image_delta(before, after):
    import numpy as np
    from local_platform.robocasa_execution.io import CAMERAS

    result = {}
    for name in CAMERAS:
        delta = np.abs(before[name].astype(np.int16) - after[name])
        result[name] = {"pixels": int((delta > 0).any(axis=2).sum()), "max": int(delta.max())}
    return result


def episode(env):
    from local_platform.robocasa_execution import io

    raw, start = env.reset(seed=SEED)
    if (start["steps"] != 0 or start["native_timestep"] != 0 or "robocasa-evaluation-" in start["xml"]
            or start["initial_observation"] != io.summary(io.observation(raw))):
        raise ValueError("Inconsistent reset or temporary path in scene XML")
    initial = frame(raw)
    previous = start["simulation_time"]
    steps = []
    for cycle in range(1, 4):
        row = env.step([0.0] * 12)
        if (row["steps"] != cycle or row["native_timestep"] != cycle or row["action_dim"] != 12
                or row["terminated"] or row["truncated"] or not math.isfinite(row["reward"])
                or not math.isclose(row["simulation_time"] - previous, 1 / 20, abs_tol=1e-7)):
            raise ValueError("Unexpected control cycle in RoboCasa simulation")
        previous = row["simulation_time"]
        steps.append({"frame": frame(row["observation"]), **{
            k: row[k] for k in ("steps", "simulation_time", "sim_state_sha256", "rng_sha256")}})
    if len({s["sim_state_sha256"] for s in steps}) != len(steps):
        raise ValueError("Simulator did not advance")
    redraw = env.rerender_observation()
    after = env.snapshot()
    if (frame(redraw)["state"] != steps[-1]["frame"]["state"]
            or any(after[k] != row[k] for k in ("steps", "native_timestep", "simulation_time",
                                                "sim_state_sha256", "rng_sha256"))):
        raise ValueError("Redraw changed the episode")
    return {"scene": start["xml_sha256"], "identity": start["identity_sha256"], "initial": initial,
            "steps": steps, "redraw": image_delta(row["observation"], redraw)}


def scene(source, task, horizon, proof):
    from config.kubernetes.images.native_robocasa import check_identity
    from local_platform.robocasa_execution import native

    _, settings, identity = native.inspect_runtime(source, task, "pretrain")
    check_identity(proof, identity)
    if settings["horizon"] != horizon or settings["control_freq"] != 20:
        raise ValueError("Unexpected horizon or frequency for " + task)
    env = native.NativeRoboCasa(source, task, "pretrain", seed=SEED, expected_identity=identity,
                               identity_scope="preconstruction")
    try:
        record = episode(env)
    finally:
        closed = env.close()
    if closed != dict(closed=True, native_sim_released=True, native_viewer_released=True):
        raise ValueError("Simulator or viewer cleanup failed")
    return dict(record, closed=closed, platform=identity["platform_source_sha256"])


def terminate(*_):
    raise SystemExit(128 + signal.SIGTERM)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-assets", action="store_true", help="Read all asset bytes instead of just the pinned manifest")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, terminate)
    start = time.monotonic()
    from config.kubernetes.images.native_robocasa import MISSING, PROJECT, SOURCES

    if ((os.getuid(), os.getgid()) != (1000, 1000) or Path.cwd() != PROJECT
            or Path(sys.prefix) != PROJECT / ".runtimes/envs/robocasa"
            or set(os.listdir("/sys/class/net")) != {"lo"}):
        raise ValueError("Use the offline unprivileged RoboCasa image worker")
    bind_device()
    from local_platform.evaluation_protocols import get_protocol

    proof = json.loads(Path("/opt/native-build/inventory.json").read_bytes())["robocasa_simulation"]
    rows = get_protocol(PROTOCOL)["configurations"]
    horizons = {row["task_id"]: row["max_steps"] for row in rows}
    if len(rows) != 50 or len(horizons) != 50 or not set(TASKS) <= horizons.keys():
        raise ValueError("Unexpected pretrain task registry")
    event("assets", assets=assets(PROJECT, args.verify_assets))
    for task in TASKS:
        event("construct", task=task)
        result = scene(SOURCES / "robocasa-source", task, horizons[task], proof)
        from robocasa.models.objects.objects import MJCFObject
        from robocasa.utils import env_utils

        if (env_utils.MJCFObject is not MJCFObject or any(Path("/tmp").glob("robocasa-evaluation-*"))
                or any(req.partition("==")[0] in sys.modules for req in MISSING)):
            raise ValueError("Unexpected resource or import in the isolated simulator")
        event("finished", task=task, **result)
    event("terminal", tasks=TASKS, protocol=PROTOCOL, seed=SEED, elapsed=round(time.monotonic() - start, 3),
          device_verified=True, official_evaluation=False, release_eligible=False)


if __name__ == "__main__":
    main()
