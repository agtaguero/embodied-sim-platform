"""Read-only Portable saved-episode checks; never starts a physics engine.

The caller binds the spec, candidate ledger and raw/publication/dataset copies.
This module recomputes geometry, rewards, success and augmentation lineage from
the saved arrays. It cannot establish contact dynamics or render provenance by
replaying them; those remain properties of the separately bound native run.
"""
from __future__ import annotations

from pathlib import Path
import re

import numpy as np

from local_platform.generation.dataset import read_episode, read_manifest, validate_arrays
from local_platform.generation.portable import profile
from local_platform.generation.portable.task import (
    CONTROL_DT, DT, JOINTS, KD, KP, ROBOT_ID, TASK_ID, retarget_targets,
    scene, script_targets, task_identity,
)


def _require(condition, message):
    if not condition:
        raise ValueError("Portable audit: " + message)


def _close(actual, expected, message, *, atol=1e-10, rtol=0):
    actual, expected = np.asarray(actual), np.asarray(expected)
    _require(actual.shape == expected.shape and np.isfinite(actual).all()
             and np.allclose(actual, expected, atol=atol, rtol=rtol), message)


def _exact(actual, expected, message):
    actual, expected = np.asarray(actual), np.asarray(expected)
    _require(actual.shape == expected.shape and actual.dtype == expected.dtype
             and actual.tobytes() == expected.tobytes(), message)


def _tcp_positions(joints):
    """Panda chain FK from saved joint coordinates, using only NumPy."""
    joints = np.asarray(joints, dtype=np.float64)
    positions = np.zeros((len(joints), 3))
    rotations = np.repeat(np.eye(3)[None], len(joints), axis=0)
    for index, (offset, quaternion, _limits, _mass) in enumerate(JOINTS):
        positions += np.einsum("nij,j->ni", rotations, offset)
        w, x, y, z = np.asarray(quaternion) / np.linalg.norm(quaternion)
        fixed = np.array([[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
                          [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
                          [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]])
        c, s = np.cos(joints[:, index]), np.sin(joints[:, index])
        turn = np.zeros((len(joints), 3, 3))
        turn[:, 0, 0], turn[:, 0, 1] = c, -s
        turn[:, 1, 0], turn[:, 1, 1], turn[:, 2, 2] = s, c, 1
        rotations = rotations @ fixed @ turn
    return positions + np.einsum("nij,j->ni", rotations, (0, 0, .20))


def _profile_contains(actual, expected):
    return (isinstance(actual, dict) and all(key in actual and _profile_contains(actual[key], value)
            for key, value in expected.items())) if isinstance(expected, dict) else actual == expected


def _saved_physics(meta, arrays, *, source=False):
    arrays, steps, _ = validate_arrays(arrays)
    _require(meta.get("T") == steps, "metadata transition count differs")
    # Captured source demonstrations add device command descriptors; all shared
    # robot, frame, timing and observation semantics must still match.
    profile_valid = _profile_contains(meta.get("profile"), profile()) if source else meta.get("profile") == profile()
    _require(meta.get("task_id") == TASK_ID and profile_valid, "task/profile differs")
    provenance, quality = meta["provenance"], meta["quality"]
    settings = provenance["scene"]
    _require(provenance.get("task_spec_sha256") == quality.get("task_spec_sha256") == task_identity(),
             "physical task identity differs")
    engine = provenance.get("engine")
    _require(engine in {"mujoco", "isaacsim"} and provenance.get("backend_id") == engine,
             "engine/backend binding differs")
    _require(provenance.get("robot_id") == ROBOT_ID and provenance.get("control_mode") == "joint_position",
             "robot/control binding differs")
    _require(isinstance(provenance.get("version"), str) and bool(provenance["version"]), "missing engine version")
    _require(provenance.get("physics_steps") == quality.get("physics_steps") == steps * 12
             and quality.get("steps") == steps and provenance.get("settle_physics_steps") == 120,
             "12-substep/settling accounting differs")
    _require(provenance.get("render_physics_steps") == quality.get("render_physics_steps") == 0,
             "renderer advanced physics")
    _require(provenance.get("physics_dt_seconds") == DT and provenance.get("control_dt_seconds") == CONTROL_DT,
             "physics/control timestep differs")
    if engine == "mujoco":
        _require(provenance.get("physics_owner") == "mujoco.mj_step"
                 and provenance.get("rgb_source") == "mujoco.Renderer"
                 and isinstance(provenance.get("render_device"), str) and bool(provenance["render_device"]),
                 "MuJoCo physics/renderer provenance differs")
        _require(provenance.get("gravity_compensation") == "arm body gravcomp=1; cube gravity enabled",
                 "MuJoCo gravity contract differs")
        _require(provenance.get("time_origin") == "first recorded state after native reset and 120 settling steps",
                 "MuJoCo time origin differs")
    else:
        _require(provenance.get("version") == "6.2.0.0" and provenance.get("active_physics_engine") == "physx"
                 and provenance.get("physics_owner") == "SimulationManager.step/PhysX"
                 and provenance.get("rgb_source") == "RTX Replicator rgb annotator", "PhysX/RTX provenance differs")
        _require(type(provenance.get("initialization_physics_steps_observed")) is int
                 and provenance["initialization_physics_steps_observed"] >= 120, "PhysX initialization count differs")
        _require(provenance.get("gravity_compensation") == "arm rigid bodies disableGravity=true; cube gravity enabled"
                 and provenance.get("kinematics") == "shared MJCF forward/Jacobian only; no MuJoCo dynamics stepping"
                 and provenance.get("time_origin") == "first recorded state after native initialization and 120 explicit settling steps",
                 "PhysX gravity/kinematics/time origin differs")
        gains = provenance.get("measured_physx_pd_gains", {})
        _close(gains.get("kp", []), KP[None], "PhysX measured stiffness differs", rtol=1e-5)
        _close(gains.get("kd", []), (KD + .1)[None], "PhysX measured damping differs", rtol=1e-5)
    shapes = {"obs__joint_position_rad": (steps+1, 7), "obs__joint_velocity_rad_s": (steps+1, 7),
              "state__tcp_position_m": (steps+1, 3), "state__cube_position_m": (steps+1, 3),
              "state__cube_quaternion_wxyz": (steps+1, 4), "state__cube_velocity_m_s": (steps+1, 3),
              "command__joint_position_target_rad": (steps, 7), "command__ee_target_world_m": (steps, 3)}
    for name, shape in shapes.items():
        _require(name in arrays and arrays[name].shape == shape, "missing/malformed " + name)
        dtype = np.float64 if engine == "mujoco" or name.startswith("command__") or name == "state__tcp_position_m" else np.float32
        _require(arrays[name].dtype == dtype, "native precision differs: " + name)
    _exact(arrays["sim_time_ns"], np.arange(steps+1, dtype=np.int64)*50_000_000, "50-ms transition clock differs")
    joints, drives = arrays["obs__joint_position_rad"], arrays["command__joint_position_target_rad"]
    limits = np.array([joint[2] for joint in JOINTS])
    _require(((drives >= limits[:, 0]+.015-1e-12) & (drives <= limits[:, 1]-.015+1e-12)).all(),
             "submitted joint targets exceed IK bounds")
    tcp_error = float(np.max(np.abs(_tcp_positions(joints) - arrays["state__tcp_position_m"])))
    _require(tcp_error <= 1e-10, "measured TCP is not FK of same-frame saved joints")
    ik_error = float(np.max(np.linalg.norm(_tcp_positions(drives)-arrays["command__ee_target_world_m"], axis=1)))
    _require(ik_error <= .008 + 1e-10, "joint commands do not reach Cartesian targets")
    _require(not np.array_equal(drives, joints[1:]), "submitted targets replaced by measured state")
    cubes, velocity = arrays["state__cube_position_m"], arrays["state__cube_velocity_m_s"]
    _close(np.linalg.norm(arrays["state__cube_quaternion_wxyz"], axis=1), np.ones(steps+1),
           "cube quaternion is not normalized", atol=3e-5 if engine == "isaacsim" else 1e-10)
    _close(cubes[0, :2], np.asarray(settings["cube_position_m"])[:2], "initial cube XY differs from seeded scene", atol=.001)
    _require(abs(float(cubes[0, 2])-.025) <= .025, "initial cube height is not settled")
    distance = np.linalg.norm(cubes[:, :2]-np.asarray(settings["goal_position_m"])[:2], axis=1)
    moved = np.linalg.norm(cubes[:, :2]-cubes[0, :2], axis=1)
    speed = np.linalg.norm(velocity, axis=1)
    success = (distance <= .035) & (moved >= .09) & (abs(cubes[:, 2]-.025) <= .025) & (speed < .12)
    _require(not bool(success[0]) and bool(success[-1]), "final stored physical success predicate failed")
    _exact(arrays["rewards"], -distance[1:].astype(np.float32), "rewards differ from measured next-state distance")
    _require(bool(arrays["terminated"][-1]) and not arrays["terminated"][:-1].any()
             and not arrays["truncated"].any(), "terminal/truncation flags differ")
    final_distance = float(np.linalg.norm(cubes[-1, :2]-np.asarray(settings["goal_position_m"])[:2]))
    final_moved = float(np.linalg.norm(cubes[-1, :2]-cubes[0, :2]))
    final_speed = float(np.linalg.norm(velocity[-1]))
    for key, value in {"goal_distance_m": final_distance, "cube_displacement_m": final_moved,
                       "final_cube_speed_m_s": final_speed}.items():
        _close(quality.get(key, float("nan")), value, "quality metric differs: " + key)
    _require(all(quality.get(key) is True for key in ("accepted", "native_success", "finite", "rgb_valid")),
             "quality flags do not describe an accepted native episode")
    _require(quality.get("success_definition") == "cube XY goal distance <= 0.035 m, moved >= 0.09 m, center height 0.025 +/- 0.025 m, speed < 0.12 m/s",
             "success definition differs")
    rgb = arrays.get("obs__rgb_overview")
    _require(rgb is not None and rgb.dtype == np.uint8 and rgb.shape == (steps+1, 120, 160, 3)
             and quality.get("rgb_frames") == steps+1, "T+1 native RGB count/type differs")
    _require(all(frame.std() > 1 for frame in rgb) and not np.array_equal(rgb[0], rgb[-1]), "blank or frozen RGB")
    return {"transitions": steps, "physics_steps": steps*12, "rgb_frames": steps+1,
            "maximum_tcp_fk_error_m": tcp_error, "maximum_command_ik_error_m": ik_error,
            "goal_distance_m": final_distance, "cube_displacement_m": final_moved,
            "final_cube_speed_m_s": final_speed}


def audit_episode(meta, arrays, spec, source_directory=None):
    """Return JSON-serializable checks or raise ValueError; no dataset-count gate.

    ``source_directory`` may locate a copied frozen source dataset. Its complete
    manifest identity and selected episode bytes must still match ``spec``.
    Individual accepted episodes can be audited independently of batch status.
    """
    try:
        return _audit_episode(meta, arrays, spec, source_directory)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError("Portable audit: malformed or missing evidence: " + str(exc)) from exc


def _audit_episode(meta, arrays, spec, source_directory):
    recipe, request, provenance = spec["recipe"], spec["request"], meta["provenance"]
    provider, method = recipe["provider"], recipe["method"].upper()
    _require(provider in {"portable_mujoco", "portable_isaacsim"}
             and method in {"SCRIPT_PLANNER", "DEMO_AUGMENT", "SOURCE_AUGMENTATION"}, "unsupported provider/method")
    _require(recipe.get("task_id") == TASK_ID and provenance.get("method") == method,
             "recipe task/method differs")
    _require(all(recipe.get(key) == provenance.get(key) for key in ("backend_id", "robot_id", "control_mode"))
             and provider == "portable_" + provenance["engine"], "frozen recipe engine binding differs")
    _require(isinstance(spec.get("sha256"), str) and provenance.get("plan_sha256") == spec["sha256"], "plan provenance differs")
    _require(meta.get("split") == request.get("split", "TRAIN"), "frozen split differs")
    match = re.fullmatch(r"candidate-([0-9]{6})", meta.get("candidate_id", ""))
    _require(match is not None, "candidate identity differs")
    index = int(match.group(1))
    _require(0 <= index < request["max_candidates"], "candidate index exceeds frozen budget")
    seed = int(request["seed"]) + index
    settings = provenance["scene"]
    lineage = None
    if method == "SCRIPT_PLANNER":
        _require(not spec.get("source") and not any(key.startswith("source_") for key in provenance),
                 "script episode has unexpected source lineage")
        expected_scene = scene(seed)
        expected_targets = script_targets(expected_scene)[1]
    else:
        source = spec["source"]
        directory = Path(source_directory if source_directory is not None else source["directory"])
        manifest = read_manifest(directory)
        _require(manifest == source["manifest"] and manifest.get("id") == source["dataset_id"],
                 "source manifest differs from frozen input")
        entries = manifest["episodes"]
        _require(bool(entries), "empty augmentation source")
        entry = entries[index % len(entries)]
        original, original_arrays = read_episode(directory, entry["path"])
        _require(original["sha256"] == entry["sha256"] == provenance.get("source_episode_sha256"),
                 "selected source SHA differs")
        _saved_physics(original, original_arrays, source=True)
        _require(provenance.get("source_dataset_id") == source["dataset_id"]
                 and provenance.get("source_candidate_id") == original["candidate_id"], "source identity differs")
        family = original.get("source_family_id")
        _require(isinstance(family, str) and bool(family) and family == entry.get("source_family_id")
                 == provenance.get("source_family_id") == meta.get("source_family_id"), "source family differs")
        _require(original.get("split") == entry.get("split") == meta["split"], "source split differs")
        _require(all(original["provenance"].get(key) == recipe.get(key)
                     for key in ("backend_id", "robot_id", "control_mode")), "source engine/control differs")
        source_scene = original["provenance"]["scene"]
        expected_scene = scene(seed + 1_000_003)
        if np.linalg.norm(np.asarray(expected_scene["cube_position_m"])-source_scene["cube_position_m"]) < .001:
            expected_scene = scene(seed + 1_000_004)
        expected_targets = retarget_targets(original_arrays["command__ee_target_world_m"], source_scene, expected_scene)
        delta = float(np.linalg.norm(np.asarray(expected_scene["cube_position_m"])-source_scene["cube_position_m"]))
        _require(delta > .001, "augmentation scene unchanged")
        _close(provenance.get("source_object_translation_delta_m"), delta, "source translation delta differs")
        _close(provenance.get("source_object_yaw_delta_rad"), expected_scene["reference_yaw_rad"]-source_scene["reference_yaw_rad"],
               "source yaw delta differs")
        _require(provenance.get("retargeting") == "object-reference-frame Cartesian target transform + fresh IK + physical re-execution",
                 "retargeting provenance differs")
        _require(np.linalg.norm(arrays["state__cube_position_m"][0]-original_arrays["state__cube_position_m"][0]) > .001,
                 "measured initial source scene reused")
        count = min(len(expected_targets), request["max_steps"])
        _require(not np.allclose(arrays["command__joint_position_target_rad"],
                                original_arrays["command__joint_position_target_rad"][:count]), "source joint commands reused")
        lineage = {"source_dataset_id": source["dataset_id"], "source_episode_sha256": original["sha256"],
                   "source_family_id": family, "split": meta["split"], "source_translation_delta_m": delta,
                   "source_arrays_checksum_verified": True, "exact_object_frame_retargeting": True}
    _require(settings == expected_scene, "deterministic seeded scene differs")
    expected_targets = expected_targets[:request["max_steps"]]
    _exact(arrays["command__ee_target_world_m"], expected_targets, "Cartesian targets differ from exact planner/retarget transform")
    _require(meta["T"] == len(expected_targets), "transition count differs from bounded command plan")
    metrics = _saved_physics(meta, arrays)
    return {"passed": True, "provider": provider, "method": method, "candidate_id": meta["candidate_id"],
            "transitions": metrics["transitions"], "physics_steps": metrics["physics_steps"],
            "checks": {key: True for key in ("seeded_scene", "transition_alignment", "clock_and_substeps",
                "same_frame_forward_kinematics", "submitted_target_kinematics", "rewards_recomputed",
                "terminal_success_recomputed", "quality_metrics_recomputed", "native_precision",
                "native_rgb_structure", "engine_provenance", "frozen_recipe_binding")},
            "metrics": metrics, "lineage": lineage,
            "limitations": ["Saved-state geometry and physical terminal predicates were recomputed without a simulator; contact dynamics and actual engine stepping were not independently replayed.",
                            "RGB contents were structurally checked, not independently rerendered; native provenance must be bound to the run by the caller."]}
