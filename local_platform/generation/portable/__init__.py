"""Bounded native data generation for one independent cross-engine task."""
from __future__ import annotations

from pathlib import Path
import time

import numpy as np

from .task import (CONTROL_DT, HOME, ROBOT_ID, TASK_ID, Kinematics, quality,
                   retarget_targets, scene, script_targets, task_identity)


class ByteBudgetExceeded(RuntimeError):
    pass


def profile():
    return {"id": "portable-panda-push.v1", "robot_id": ROBOT_ID,
            "control_hz": 1 / CONTROL_DT, "world_frame": "right-handed Z-up, base origin, metres",
            "quaternion_order": "wxyz", "joint_order": [f"joint{i}" for i in range(1, 8)],
            "observation": {"obs__joint_position_rad": "measured arm joint angles (rad)",
                            "obs__joint_velocity_rad_s": "measured arm joint velocities (rad/s)",
                            "obs__rgb_overview": "native camera RGB uint8 [H,W,3], post-step measured state"},
            "privileged_state": {"state__tcp_position_m": "FK of measured joints, world (m)",
                                 "state__cube_position_m": "engine measured cube centre, world (m)",
                                 "state__cube_quaternion_wxyz": "engine measured cube world orientation",
                                 "state__cube_velocity_m_s": "engine measured cube linear velocity, world (m/s)"},
            "commands": {"command__joint_position_target_rad": "submitted joint drive target (rad), not measured state",
                         "command__ee_target_world_m": "Cartesian planner target, world (m), not measured state"},
            "reward": "negative measured cube XY distance to goal (m)",
            "timing": "obs/state t precedes command t; resulting state t+1 follows 12 physics steps at 240 Hz",
            "camera": {"resolution": [160, 120], "view": "overview", "native_renderer": True},
            "limitations": "Panda kinematic chain with explicit primitive link geometry/inertias and rigid pusher; not official Panda asset or official benchmark"}


def run_episode(engine, kin, targets, q, settings, *, deadline=None, max_steps=1000,
                max_bytes=512*1024**2):
    states, images, commands = [engine.state()], [], []
    first_image = engine.image()
    if first_image is not None:
        images.append(first_image)
    buffer_bytes = sum(value.nbytes for value in states[0].values()) + (first_image.nbytes if first_image is not None else 0)
    if buffer_bytes > max_bytes:
        raise ByteBudgetExceeded("Candidate observation exceeds remaining byte budget")
    submitted_targets = []
    for target in targets[:max_steps]:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Generation wall budget reached during candidate")
        q = kin.solve(target, q)
        engine.step(q)
        commands.append(q.copy())
        submitted_targets.append(np.asarray(target).copy())
        state = engine.state()
        image = engine.image()
        buffer_bytes += sum(value.nbytes for value in state.values()) + q.nbytes + np.asarray(target).nbytes + 32
        buffer_bytes += image.nbytes if image is not None else 0
        if buffer_bytes > max_bytes:
            raise ByteBudgetExceeded("Candidate trajectory exceeds remaining byte budget")
        states.append(state)
        if image is not None:
            images.append(image)
    measured = {key: np.stack([state[key] for state in states]) for key in states[0]}
    result = quality(measured, settings)
    count = len(commands)
    if not count:
        raise ValueError("Candidate has no transitions")
    # Retain native precision: rounding a submitted drive can change subsequent
    # contact dynamics, and a rounded state is no longer the measured value.
    arrays = {("obs__" if name.startswith("joint_") else "state__") + name: value
              for name, value in measured.items()}
    if images:
        arrays["obs__rgb_overview"] = np.stack(images)
    rgb_valid = bool(images and len(images) == len(states) and arrays["obs__rgb_overview"].dtype == np.uint8
                     and arrays["obs__rgb_overview"].shape == (len(states), 120, 160, 3)
                     and arrays["obs__rgb_overview"].std() > 1)
    result["rgb_valid"] = rgb_valid
    result["accepted"] = bool(result["accepted"] and rgb_valid)
    arrays["command__joint_position_target_rad"] = np.stack(commands)
    arrays["command__ee_target_world_m"] = np.stack(submitted_targets)
    arrays["rewards"] = -np.linalg.norm(measured["cube_position_m"][1:, :2] - np.asarray(settings["goal_position_m"])[:2], axis=1).astype(np.float32)
    arrays["terminated"] = np.zeros(count, dtype=bool)
    arrays["truncated"] = np.zeros(count, dtype=bool)
    arrays["terminated"][-1] = result["native_success"]
    arrays["truncated"][-1] = not result["native_success"]
    arrays["sim_time_ns"] = np.arange(count + 1, dtype=np.int64) * round(CONTROL_DT * 1e9)
    result.update(steps=count, physics_steps=engine.steps,
                  rgb_frames=len(images), render_physics_steps=0,
                  task_spec_sha256=task_identity())
    return arrays, result


def _source_episode(spec, index):
    from ..dataset import read_episode
    source = spec.get("source")
    if not isinstance(source, dict) or not source.get("manifest", {}).get("episodes"):
        raise ValueError("Object-relative augmentation requires a validated source dataset")
    entries = source["manifest"]["episodes"]
    entry = entries[index % len(entries)]
    metadata, arrays = read_episode(source["directory"], entry["path"])
    if metadata["sha256"] != entry["sha256"]:
        raise ValueError("Source episode differs from frozen source manifest")
    if metadata.get("task_id") != TASK_ID or metadata["profile"].get("robot_id") != ROBOT_ID:
        raise ValueError("Source robot/task is incompatible with the portable retargeter")
    if metadata["provenance"].get("task_spec_sha256") != task_identity():
        raise ValueError("Source physical task specification differs")
    if not metadata.get("quality", {}).get("native_success"):
        raise ValueError("Only successful source demonstrations may be augmented")
    if metadata.get("split", "TRAIN") != spec["request"].get("split", "TRAIN"):
        raise ValueError("Augmentation cannot cross source dataset split")
    binding = spec.get("recipe", {})
    if binding and any(metadata["provenance"].get(field) != binding.get(field)
                       for field in ("backend_id", "robot_id", "control_mode")):
        raise ValueError("Portable augmentation requires the same engine/robot/control binding")
    required = {"command__ee_target_world_m", "state__tcp_position_m", "state__cube_position_m", "obs__joint_position_rad"}
    if not required <= arrays.keys() or "scene" not in metadata["provenance"]:
        raise ValueError("Source lacks Cartesian targets/object reference frame")
    return metadata, arrays


def generate(spec, output_dir, emit):
    """Generate native episodes; accepted artifacts are immutable writer outputs."""
    from ..dataset import write_episode
    request, recipe = spec["request"], spec["recipe"]
    if recipe["task_id"] != TASK_ID:
        raise ValueError("Portable provider only implements its independently named PushCube task")
    provider = recipe["provider"]
    if provider not in {"portable_mujoco", "portable_isaacsim"}:
        raise ValueError("Unknown portable physics provider")
    method = recipe["method"].upper()
    if method not in {"SCRIPT_PLANNER", "DEMO_AUGMENT", "SOURCE_AUGMENTATION"}:
        raise ValueError("Unsupported generation method")
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + request["max_wall_seconds"]
    resume = spec.get("resume", {})
    complete = set(resume.get("completed_indices", []))
    accepted = int(resume.get("accepted_episodes", 0))
    results, stopped, session = [], None, None
    try:
        for index in range(request["max_candidates"]):
            if accepted >= request["target_episodes"]:
                stopped = "target_reached"
                break
            if index in complete:
                continue
            if time.monotonic() >= deadline:
                stopped = "wall_budget"
                break
            seed = int(request["seed"]) + index
            candidate_id = f"candidate-{index:06d}"
            report = {"candidate_id": candidate_id, "index": index, "seed": seed, "status": "rejected"}
            engine = None
            try:
                used_bytes = sum(path.stat().st_size for path in (Path(output_dir)/"episodes").glob("*") if path.is_file())
                remaining = min(512*1024**2, request["max_bytes"] - used_bytes)
                if remaining <= 0:
                    raise ByteBudgetExceeded("Dataset byte budget reached")
                settings = scene(seed)
                kin = Kinematics(settings)
                start, targets = script_targets(settings)
                lineage = {}
                if method != "SCRIPT_PLANNER":
                    metadata, source_arrays = _source_episode(spec, index)
                    source_scene = metadata["provenance"]["scene"]
                    # Independent deterministic random stream: the default seed
                    # must not silently recreate an identical source scene.
                    settings = scene(seed + 1_000_003)
                    if np.linalg.norm(np.asarray(settings["cube_position_m"])-source_scene["cube_position_m"]) < .001:
                        settings = scene(seed + 1_000_004)
                    kin = Kinematics(settings)
                    targets = retarget_targets(source_arrays["command__ee_target_world_m"], source_scene, settings)
                    # Start from transformed measured source initial TCP, then
                    # solve new joint configurations in the destination engine.
                    start = retarget_targets(source_arrays["state__tcp_position_m"][:1], source_scene, settings)[0]
                    lineage = {"source_dataset_id": spec["source"]["dataset_id"],
                               "source_episode_sha256": metadata["sha256"],
                               "source_candidate_id": metadata["candidate_id"],
                               "source_family_id": metadata.get("source_family_id"),
                               "source_object_translation_delta_m": float(np.linalg.norm(np.asarray(settings["cube_position_m"])-source_scene["cube_position_m"])),
                               "source_object_yaw_delta_rad": settings["reference_yaw_rad"]-source_scene["reference_yaw_rad"],
                               "retargeting": "object-reference-frame Cartesian target transform + fresh IK + physical re-execution"}
                q = kin.solve(start, HOME, iterations=250)
                if provider == "portable_mujoco":
                    from .engines import MujocoEngine
                    engine = MujocoEngine(settings, q, rgb=True)
                else:
                    from .isaac import IsaacEngine, IsaacSession
                    if session is None:
                        session = IsaacSession(rgb=True)
                    engine = IsaacEngine(settings, q, session=session)
                arrays, result = run_episode(engine, kin, targets, q, settings,
                    deadline=deadline, max_steps=request["max_steps"], max_bytes=remaining)
                report["quality"] = result
                if result["accepted"]:
                    provenance = dict(engine.provenance, scene=settings, robot_id=ROBOT_ID,
                        backend_id=recipe["backend_id"], control_mode=recipe["control_mode"],
                        task_spec_sha256=task_identity(), method=method,
                        plan_sha256=spec.get("sha256"), **lineage)
                    metadata = {"task_id": TASK_ID, "profile": profile(), "provenance": provenance,
                                "quality": result, "split": request.get("split", "TRAIN")}
                    if lineage.get("source_family_id"):
                        metadata["source_family_id"] = lineage["source_family_id"]
                    report["episode_path"] = write_episode(output_dir, candidate_id, arrays, metadata,
                                                           max_bytes=remaining)
                    candidate_files = [Path(output_dir)/"episodes"/(candidate_id+suffix) for suffix in (".npz", ".json")]
                    if sum(path.stat().st_size for path in candidate_files) > remaining:
                        # Only this unpublished candidate belongs to this call.
                        for path in candidate_files:
                            path.unlink()
                        del report["episode_path"]
                        raise ByteBudgetExceeded("Candidate stored artifact exceeds remaining byte budget")
                    report["status"] = "accepted"
                    accepted += 1
                else:
                    report["reason"] = "Native physical task success gate failed"
            except ByteBudgetExceeded as exc:
                report["reason"] = str(exc)
                stopped = "byte_budget"
            except TimeoutError as exc:
                report["reason"] = str(exc)
                stopped = "wall_budget"
            except (ValueError, RuntimeError) as exc:
                report["reason"] = str(exc)
            finally:
                if engine is not None:
                    engine.close()
            if report["status"] == "rejected" and "quality" in report:
                report["quality"]["accepted"] = False
            results.append(report)
            emit("candidate", **report)
            if stopped:
                break
        if stopped is None:
            stopped = "target_reached" if accepted >= request["target_episodes"] else "candidate_budget"
        return {"candidates": results, "stopped_reason": stopped}
    finally:
        # Kit may terminate its Python process when closing. Let the worker
        # persist provider-result.json first; its shutdown handler closes Kit.
        if session is not None:
            import atexit
            atexit.register(session.close)
