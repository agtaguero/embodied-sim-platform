#!/usr/bin/env python3
"""One bounded official RoboCasa MimicGen preparation and generation attempt.

This diagnostic does not publish data, alter an algorithm, or open admission.
Each phase runs once in its own process group. Original official output and a
separate real terminal snapshot are kept for inspection, including on failure.
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.validation.http_client import PlatformHTTP
CAMERAS = ["robot0_agentview_left", "robot0_eye_in_hand"]
TERMINAL = {"succeeded", "partial", "failed", "cancelled", "canceled", "interrupted", "completed", "complete"}


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def save(path, value):
    from local_platform.data_assets.dataset import atomic_json
    atomic_json(path, value)


def official_pretrain_binding(runtime_root):
    """Read the current official split configuration without importing a scene."""
    path = runtime_root / ".runtimes/sources/robocasa-source/robocasa/utils/env_utils.py"
    tree = ast.parse(path.read_text())
    create = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "create_env")
    bindings = []
    for node in ast.walk(create):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "split"
                and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
                and len(test.comparators) == 1 and isinstance(test.comparators[0], ast.Constant)
                and test.comparators[0].value == "pretrain"):
            bindings.append({target.id: ast.literal_eval(statement.value) for statement in node.body
                             if isinstance(statement, ast.Assign) for target in statement.targets
                             if isinstance(target, ast.Name)})
    expected = {"obj_instance_split": "pretrain", "layout_ids": -2, "style_ids": -2, "layout_and_style_ids": None}
    if bindings != [expected]:
        raise ValueError("Current official pretrain configuration differs from the reviewed compatibility binding")
    return {"source_path": str(path), "sha256": sha(path), "official_create_env_split": "pretrain",
            "official_values": expected, "only_applied_change": {"obj_instance_split": {"from": "train", "to": "pretrain"}},
            "reason": "The original MimicGen train value was rejected by current RoboCasa object sampling; use its official pretrain value"}


def idle(url, *, token_file=None):
    result = {"checked_at": now(), "coordination": "observed idle, not a global compute lease"}
    client = PlatformHTTP(url, token_file)
    for endpoint in ("/api/runs?status=running", "/api/runs?status=queued", "/api/generations"):
        with client.open(endpoint, timeout=15) as response:
            data = json.load(response)
        items = data.get("items")
        if not isinstance(items, list):
            raise ValueError("Unexpected live activity response: " + endpoint)
        active = [{"id": item.get("id"), "status": item.get("status")} for item in items
                  if str(item.get("status", "")).lower() not in TERMINAL]
        if active:
            raise RuntimeError("Live activity: " + repr(active))
        result[endpoint] = {"active": [], "total": data.get("total", len(items))}
    compute = subprocess.check_output(["nvidia-smi", "--query-compute-apps=pid,process_name,used_gpu_memory",
                                       "--format=csv,noheader"], text=True, timeout=15).strip()
    gpu = subprocess.check_output(["nvidia-smi", "--query-gpu=index,utilization.gpu,memory.used",
                                   "--format=csv,noheader,nounits"], text=True, timeout=15).strip()
    if compute or any(int(line.split(",")[1].strip()) > 0 for line in gpu.splitlines()):
        raise RuntimeError("GPU is occupied: " + compute + " " + gpu)
    result.update(gpu_compute_processes=[], gpu_index_utilization_memory_mib=gpu)
    return result


def prepare(args):
    import h5py
    from local_platform.generation.robocasa_mimicgen_source import prepare_input
    source = prepare_input(args.runtime_root, n=10, output_directory=args.output_dir / "input")
    save(args.output_dir / "input-identity.json", {
        "hdf5_path": source["hdf5_path"], "sha256": source["sha256"],
        "provenance_path": source["provenance_path"], "provenance_sha256": sha(source["provenance_path"]),
        "source_count": len(source["selected_episodes"]), "input_classification": source["classification"]})
    from mimicgen.scripts.prepare_src_dataset import prepare_src_dataset
    target = args.output_dir / "prepared.hdf5"
    if target.exists():
        raise FileExistsError(target)
    prepare_src_dataset(dataset_path=source["hdf5_path"], env_interface_name="MG_PnPCounterToSink",
                        env_interface_type="robosuite", filter_key=None, n=10, output_path=str(target))
    with h5py.File(target, "r") as data:
        demos = sorted(data["data"], key=lambda key: int(key[5:]))
        if len(demos) != 10 or any("datagen_info" not in data["data"][key] for key in demos):
            raise ValueError("Official preparation did not annotate all ten source episodes")
    if sha(source["hdf5_path"]) != source["sha256"]:
        raise ValueError("Source conversion file changed during preparation")
    return {"status": "passed", "prepared_hdf5": str(target), "sha256": sha(target), "demos": demos}


def generate(args):
    import numpy as np
    import mimicgen
    import robomimic
    import robocasa
    import robosuite
    from mimicgen.configs import config_factory, MG_TaskSpec
    from mimicgen.datagen.data_generator import DataGenerator
    from mimicgen.env_interfaces.base import make_interface
    from mimicgen.utils import file_utils as files, robomimic_utils as environments
    from robomimic.utils.file_utils import get_env_metadata_from_dataset

    source_dir = args.prepared_source_dir or args.output_dir
    prepared = source_dir / "prepared.hdf5"
    prepare_report = json.loads((source_dir / "prepare-result.json").read_text())
    if prepare_report["status"] != "passed" or sha(prepared) != prepare_report["sha256"]:
        raise ValueError("Prepared source differs from completed preparation")
    template = args.runtime_root / ".runtimes/sources/robocasa-mimicgen-source/mimicgen/exps/templates/robocasa/single_stage/kitchen_pnp/PnPCounterToSink.json"
    external = json.loads(template.read_text())
    config = config_factory(external["name"], config_type=external["type"])
    with config.values_unlocked():
        config.update(external)
        config.experiment.source.dataset_path = str(prepared)
        config.experiment.source.filter_key = None
        config.experiment.source.n = 10
        config.experiment.seed = 1
        config.experiment.generation.guarantee = False
        config.experiment.generation.num_trials = 1
        config.experiment.render_video = False
        if args.official_pretrain_compat:
            fixed = json.loads((args.output_dir / "official-pretrain-compat.json").read_text())
            if official_pretrain_binding(args.runtime_root) != fixed:
                raise ValueError("Official pretrain compatibility source changed after preflight")
            original = dict(config.experiment.task.kwargs)
            if original != {"layout_ids": -2, "style_ids": -2, "obj_instance_split": "train"}:
                raise ValueError("MimicGen template task kwargs differ from the reviewed defaults")
            config.experiment.task.kwargs["obj_instance_split"] = "pretrain"
    save(args.output_dir / "resolved-config.json", json.loads(config.dump()))
    selected = files.get_all_demos_from_dataset(str(prepared), filter_key=None, n=10)
    metadata = get_env_metadata_from_dataset(dataset_path=str(prepared))
    metadata["env_kwargs"].update(dict(config.experiment.task.kwargs))
    random.seed(1)
    np.random.seed(1)
    # Same official creation path and seed formula (experiment seed * 100 + process 0).
    # Cameras change recorded observations only. The explicit compatibility mode
    # changes only the split label to the current official pretrain value.
    env = environments.create_env(env_meta=metadata, env_name=config.experiment.task.name,
        robot=config.experiment.task.robot, gripper=config.experiment.task.gripper,
        camera_names=CAMERAS, camera_height=128, camera_width=128, seed=100)
    commands, rewards, dones, successes, times = [], [], [], [], []

    class Recorder:
        def __getattr__(self, name):
            return getattr(env, name)

        def step(self, action):
            original = np.array(action, copy=True)
            result = env.step(action)
            commands.append(original)
            rewards.append(float(result[1]))
            dones.append(bool(env.base_env.done))
            successes.append(bool(env.is_success()["task"]))
            times.append(float(env.base_env.sim.data.time))
            return result

    result = None
    try:
        interface = make_interface("MG_PnPCounterToSink", "robosuite", env=env.base_env)
        generator = DataGenerator(task_spec=MG_TaskSpec.from_json(config.task.task_spec.dump()),
                                  dataset_path=str(prepared), demo_keys=selected)
        save(args.output_dir / "generation-start.json", {
            "started_at": now(), "experiment_seed": 1, "environment_seed": 100,
            "max_candidates": 1, "template_sha256": sha(template),
            "selected_source_keys": selected, "valid_source_keys": generator.demo_keys,
            "excluded_source_keys": sorted(set(selected) - set(generator.demo_keys)),
            "task_kwargs": dict(config.experiment.task.kwargs),
            "observation_override": {"camera_names": CAMERAS, "resolution": [128, 128]},
            "algorithm_modified": False, "controller_modified": False,
            "official_pretrain_compat": args.official_pretrain_compat,
            "imports": {module.__name__: str(Path(module.__file__).resolve())
                        for module in (mimicgen, robomimic, robocasa, robosuite)}})
        result = generator.generate(env=Recorder(), env_interface=interface,
            select_src_per_subtask=config.experiment.generation.select_src_per_subtask,
            transform_first_robot_pose=config.experiment.generation.transform_first_robot_pose,
            interpolate_from_last_target_pose=config.experiment.generation.interpolate_from_last_target_pose,
            render=False, video_writer=None, pause_subtask=False)
        if not commands or not np.array_equal(np.asarray(commands), result["actions"]):
            raise ValueError("Official output actions differ from actual submitted commands")
        before = np.array(env.base_env.sim.get_state().flatten(), copy=True)
        native_success_before_forward = bool(env.is_success()["task"])
        env.base_env.sim.forward()  # Current derived poses only; no physics/controller step.
        if not np.array_equal(before, env.base_env.sim.get_state().flatten()):
            raise ValueError("Final observation forward changed physical state")
        final = env.get_state()
        observations = env.get_observation()
        final_success = bool(env.is_success()["task"])
        arrays = {"final_state": final["states"], "actions": np.asarray(commands),
                  "returned_rewards": np.asarray(rewards), "native_done": np.asarray(dones),
                  "native_success_after_calls": np.asarray(successes), "native_time_seconds": np.asarray(times)}
        for key, value in observations.items():
            value = np.asarray(value)
            if value.dtype.kind in "buif" and value.size:
                arrays["final_obs__" + key] = value
        images = [key for key, value in arrays.items() if key.startswith("final_obs__")
                  and value.shape == (128, 128, 3) and value.dtype == np.uint8]
        if len(images) < len(CAMERAS):
            raise ValueError("Final snapshot lacks both actual RGB cameras")
        np.savez_compressed(args.output_dir / "actual-final-and-commands.npz", **arrays)
        save(args.output_dir / "final-metadata.json", {key: value for key, value in final.items() if key != "states"})
        official = args.output_dir / "official-candidate-0"
        official.mkdir()
        files.write_demo_to_hdf5(folder=str(official), env=env, initial_state=result["initial_state"],
            states=result["states"], observations=result["observations"], datagen_info=result["datagen_infos"],
            actions=result["actions"], src_demo_inds=result["src_demo_inds"], src_demo_labels=result["src_demo_labels"])
        hdf5 = next(official.glob("*.hdf5"))
        source_keys = [generator.demo_keys[int(index)] for index in result["src_demo_inds"]]
        return {"status": "passed" if bool(result["success"]) else "candidate_failed",
            "attempted_candidates": 1, "official_success": bool(result["success"]),
            "native_final_success_before_forward": native_success_before_forward,
            "native_final_success": final_success, "official_hdf5": str(hdf5), "official_hdf5_sha256": sha(hdf5),
            "final_snapshot_sha256": sha(args.output_dir / "actual-final-and-commands.npz"),
            "steps": len(commands), "reward_count": len(rewards), "reward_sum": float(sum(rewards)),
            "source_demo_inds": [int(index) for index in result["src_demo_inds"]], "source_demo_keys": source_keys,
            "official_state_count": len(result["states"]), "real_terminal_saved": True,
            "t_plus_one_state_count": len(result["states"]) + 1, "final_image_fields": images,
            "new_scene_initial_model_sha256": hashlib.sha256(result["initial_state"]["model"].encode()).hexdigest(),
            "new_scene_initial_ep_meta_sha256": hashlib.sha256(result["initial_state"]["ep_meta"].encode()).hexdigest()}
    finally:
        if result is None:
            save(args.output_dir / "generation-incomplete.json", {"attempted_candidates": 1,
                "completed_control_calls": len(commands), "reward_count": len(rewards)})
        env.base_env.close()


def size(directory):
    return sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())


def stop(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)
    except ProcessLookupError:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--live-url", default="http://127.0.0.1:8080")
    parser.add_argument("--auth-token-file", type=Path, help="Access token file for the target platform instance")
    parser.add_argument("--phase", choices=("prepare", "generate"))
    parser.add_argument("--official-pretrain-compat", action="store_true",
                        help="Use the current official pretrain split label in one new, bounded generation attempt")
    parser.add_argument("--prepared-source-dir", type=Path,
                        help="Reuse a previously passed preparation by SHA; never copy or modify its HDF5")
    args = parser.parse_args()
    args.runtime_root, args.output_dir = args.runtime_root.resolve(), args.output_dir.resolve()
    if args.prepared_source_dir:
        args.prepared_source_dir = args.prepared_source_dir.resolve()
    if bool(args.prepared_source_dir) != args.official_pretrain_compat:
        raise ValueError("Prepared-source reuse and official-pretrain compatibility must be explicitly selected together")
    if args.prepared_source_dir == args.output_dir:
        raise ValueError("Compatibility validation must use a distinct attempt directory")
    if sys.flags.optimize or os.environ.get("PYTHONDONTWRITEBYTECODE") != "1":
        raise ValueError("Probe requires assertions enabled and PYTHONDONTWRITEBYTECODE=1")
    if args.phase:
        started = time.monotonic()
        try:
            result = {"prepare": prepare, "generate": generate}[args.phase](args)
        except BaseException as error:
            result = {"status": "failed", "error_type": type(error).__name__, "error": str(error)}
            traceback.print_exc()
        result.update(finished_at=now(), elapsed_seconds=time.monotonic() - started)
        save(args.output_dir / (args.phase + "-result.json"), result)
        return 0 if result["status"] == "passed" else 1
    source_dir = args.prepared_source_dir or args.output_dir
    budget_path = source_dir / "execution-budget.json"
    budget = json.loads(budget_path.read_text())
    if (budget["source_count"] != 10 or budget["source_preparation_timeout_seconds"] != 600
            or budget["smoke"] != {"max_candidates": 1, "timeout_seconds": 300, "max_bytes": 1073741824}):
        raise ValueError("Expected the reviewed single-candidate G1 budget")
    reuse = None
    if args.official_pretrain_compat:
        prepared = source_dir / "prepared.hdf5"
        prepare_path = source_dir / "prepare-result.json"
        prepared_result = json.loads(prepare_path.read_text())
        previous_path = source_dir / "native-smoke.json"
        previous = json.loads(previous_path.read_text())
        if prepared_result["status"] != "passed" or sha(prepared) != prepared_result["sha256"]:
            raise ValueError("Cannot reuse an unverified or changed prepared source")
        prior_attempt = json.loads((source_dir / "generation-incomplete.json").read_text())
        if previous["status"] != "failed" or prior_attempt.get("attempted_candidates") != 1:
            raise ValueError("Compatibility probe requires the recorded original single failed attempt")
        binding = official_pretrain_binding(args.runtime_root)
        args.output_dir.mkdir(parents=False, exist_ok=False)
        save(args.output_dir / "official-pretrain-compat.json", binding)
        reuse = {"directory": str(source_dir), "prepared_hdf5": str(prepared), "sha256": sha(prepared),
                 "prepare_result_sha256": sha(prepare_path), "previous_smoke_sha256": sha(previous_path),
                 "previous_attempted_candidates": 1, "current_candidate_attempt_number": 2,
                 "prepared_source_copied": False, "preparation_reexecuted": False}
        save(args.output_dir / "prepared-source-reuse.json", reuse)
    report_path = args.output_dir / "native-smoke.json"
    if report_path.exists():
        raise FileExistsError("A smoke attempt already exists; automatic retry is forbidden")
    report = {"schema_version": "robocasa-mimicgen-native-smoke.v1", "started_at": now(), "status": "running",
              "budget_sha256": sha(budget_path), "script_sha256": sha(__file__), "python": sys.executable,
              "runtime_note": budget["runtime_note"], "phases": [], "algorithm_modified": False}
    if reuse:
        report.update(prepared_source_reuse=reuse, official_pretrain_compat=True)
    save(report_path, report)
    environment = os.environ.copy()
    environment.pop("SIM_PLATFORM_AUTH_TOKEN", None)
    environment.pop("PYTHONOPTIMIZE", None)
    environment.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", MUJOCO_GL="egl",
        PYTHONPATH=os.pathsep.join((str(ROOT), str(args.runtime_root / ".runtimes/sources/robocasa-source"),
                                  str(args.runtime_root / ".runtimes/sources/robocasa-robosuite-source"))))
    try:
        phases = (("generate", 300),) if reuse else (("prepare", 600), ("generate", 300))
        for phase, seconds in phases:
            preflight = idle(args.live_url, token_file=args.auth_token_file)
            save(args.output_dir / (phase + "-preflight.json"), preflight)
            marker = args.output_dir / (phase + "-attempt.json")
            with marker.open("x") as stream:
                json.dump({"started_at": now(), "timeout_seconds": seconds, "max_bytes": 1073741824}, stream)
            command = [sys.executable, str(Path(__file__).resolve()), "--runtime-root", str(args.runtime_root),
                       "--output-dir", str(args.output_dir), "--phase", phase]
            if reuse:
                command += ["--official-pretrain-compat", "--prepared-source-dir", str(source_dir)]
            with (args.output_dir / (phase + ".log")).open("x") as log:
                process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                           env=environment, cwd=ROOT, start_new_session=True)
                deadline, reason = time.monotonic() + seconds, None
                try:
                    while process.poll() is None:
                        if time.monotonic() > deadline or size(args.output_dir) > 1073741824:
                            reason = "wall_time_budget" if time.monotonic() > deadline else "byte_budget"
                            stop(process)
                            break
                        time.sleep(.25)
                finally:
                    if process.poll() is None:
                        stop(process)
            path = args.output_dir / (phase + "-result.json")
            result = json.loads(path.read_text()) if path.exists() else {"status": "failed", "reason": reason or "missing_result"}
            result.update(phase=phase, returncode=process.returncode, supervised_stop_reason=reason)
            report["phases"].append(result)
            save(report_path, report)
            if process.returncode or result["status"] != "passed":
                report["status"] = "failed"
                break
        else:
            report["status"] = "passed"
    except BaseException as error:
        report.update(status="failed", error_type=type(error).__name__, error=str(error))
        traceback.print_exc()
    report.update(finished_at=now(), retained_bytes=size(args.output_dir))
    save(report_path, report)
    print(json.dumps({"status": report["status"], "report": str(report_path)}))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
