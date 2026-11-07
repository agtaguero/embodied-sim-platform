"""Pure saved-data audit tests: synthetic arrays are never native-run evidence."""
import copy

import numpy as np
import pytest

from local_platform.generation.dataset import digest, publish_dataset, read_episode, write_episode
from local_platform.generation.portable import profile
from local_platform.generation.portable.task import (
    CONTROL_DT, DT, HOME, JOINTS, KD, KP, ROBOT_ID, TASK_ID, quality,
    retarget_targets, scene, script_targets, task_identity,
)
from scripts.validation.runtime_layout_portable_audit import _saved_physics, _tcp_positions, audit_episode


def _spec(engine="mujoco", method="SCRIPT_PLANNER", source=None):
    value = {"recipe": {"id": "portable-test", "provider": "portable_"+engine,
                       "method": method, "backend_id": engine, "robot_id": ROBOT_ID,
                       "task_id": TASK_ID, "control_mode": "joint_position"},
             "request": {"seed": 42, "max_candidates": 3, "max_steps": 1000, "split": "TRAIN"}}
    if source is not None:
        value["source"] = source
    value["sha256"] = digest(value)
    return value


def _synthetic_joints(targets):
    # Numerical geometry only: this creates auditable fixture targets, never a
    # physical rollout. Unit tests below separately pin the analytical FK.
    q = np.repeat(HOME[None], len(targets), axis=0)
    bounds = np.array([joint[2] for joint in JOINTS])
    for _ in range(240):
        error = targets-_tcp_positions(q)
        if np.linalg.norm(error, axis=1).max() < .0001:
            break
        columns = []
        for joint in range(7):
            delta = np.zeros_like(q)
            delta[:, joint] = 1e-5
            columns.append((_tcp_positions(q+delta)-_tcp_positions(q-delta))/2e-5)
        jac = np.stack(columns, axis=2)
        increment = np.einsum("nji,nj->ni", jac, np.linalg.solve(jac @ jac.transpose(0, 2, 1)+1e-4*np.eye(3), error[..., None])[..., 0])
        q = np.clip(q+np.clip(increment, -.08, .08), bounds[:, 0]+.015, bounds[:, 1]-.015)
    assert np.linalg.norm(targets-_tcp_positions(q), axis=1).max() < .008
    return q


def _episode(spec, original=None):
    engine = spec["recipe"]["backend_id"]
    settings = scene(42 if original is None else 1_000_045)
    targets = script_targets(settings)[1]
    lineage = {}
    if original is not None:
        source_meta, source_arrays = original
        source_scene = source_meta["provenance"]["scene"]
        targets = retarget_targets(source_arrays["command__ee_target_world_m"], source_scene, settings)
        lineage = {"source_dataset_id": spec["source"]["dataset_id"], "source_episode_sha256": source_meta["sha256"],
                   "source_candidate_id": source_meta["candidate_id"], "source_family_id": source_meta["source_family_id"],
                   "source_object_translation_delta_m": float(np.linalg.norm(np.asarray(settings["cube_position_m"])-source_scene["cube_position_m"])),
                   "source_object_yaw_delta_rad": settings["reference_yaw_rad"]-source_scene["reference_yaw_rad"],
                   "retargeting": "object-reference-frame Cartesian target transform + fresh IK + physical re-execution"}
    commands = _synthetic_joints(targets)
    joints = np.vstack([commands[:1], commands])+1e-5
    dtype = np.float64 if engine == "mujoco" else np.float32
    joints = joints.astype(dtype)
    cubes = np.linspace(settings["cube_position_m"], settings["goal_position_m"], 121).astype(dtype)
    states = {"joint_position_rad": joints, "joint_velocity_rad_s": np.zeros((121, 7), dtype=dtype),
              "tcp_position_m": _tcp_positions(joints), "cube_position_m": cubes,
              "cube_quaternion_wxyz": np.tile([1, 0, 0, 0], (121, 1)).astype(dtype),
              "cube_velocity_m_s": np.zeros((121, 3), dtype=dtype)}
    arrays = {("obs__" if key.startswith("joint_") else "state__")+key: value for key, value in states.items()}
    rgb = np.tile(np.arange(120*160*3, dtype=np.uint8).reshape(1, 120, 160, 3), (121, 1, 1, 1))
    rgb[-1] = 255-rgb[-1]
    arrays.update(command__joint_position_target_rad=commands, command__ee_target_world_m=targets,
                  obs__rgb_overview=rgb, rewards=-np.linalg.norm(cubes[1:, :2]-np.asarray(settings["goal_position_m"])[:2], axis=1).astype(np.float32),
                  sim_time_ns=np.arange(121, dtype=np.int64)*50_000_000,
                  terminated=np.array([False]*119+[True]), truncated=np.zeros(120, dtype=bool))
    result = dict(quality(states, settings), rgb_valid=True, steps=120, physics_steps=1440,
                  rgb_frames=121, render_physics_steps=0, task_spec_sha256=task_identity())
    provenance = {"engine": engine, "version": "3.3.0" if engine == "mujoco" else "6.2.0.0",
                  "backend_id": engine, "robot_id": ROBOT_ID, "control_mode": "joint_position",
                  "task_spec_sha256": task_identity(), "scene": settings,
                  "physics_steps": 1440, "settle_physics_steps": 120, "render_physics_steps": 0,
                  "physics_dt_seconds": DT, "control_dt_seconds": CONTROL_DT,
                  "method": spec["recipe"]["method"], "plan_sha256": spec["sha256"], **lineage}
    if engine == "mujoco":
        provenance.update(physics_owner="mujoco.mj_step", rgb_source="mujoco.Renderer", render_device="synthetic-test-only",
                          gravity_compensation="arm body gravcomp=1; cube gravity enabled",
                          time_origin="first recorded state after native reset and 120 settling steps")
    else:
        provenance.update(physics_owner="SimulationManager.step/PhysX", active_physics_engine="physx",
                          rgb_source="RTX Replicator rgb annotator", initialization_physics_steps_observed=122,
                          measured_physx_pd_gains={"kp": KP[None].tolist(), "kd": (KD+.1)[None].tolist()},
                          gravity_compensation="arm rigid bodies disableGravity=true; cube gravity enabled",
                          kinematics="shared MJCF forward/Jacobian only; no MuJoCo dynamics stepping",
                          time_origin="first recorded state after native initialization and 120 explicit settling steps")
    return {"T": 120, "candidate_id": "candidate-000000", "task_id": TASK_ID, "profile": profile(),
            "provenance": provenance, "quality": result, "source_family_id": "family-source", "split": "TRAIN"}, arrays


@pytest.fixture(scope="module", params=["mujoco", "isaacsim"])
def valid(request):
    spec = _spec(request.param)
    meta, arrays = _episode(spec)
    return meta, arrays, spec


def test_fk_zero_joint_chain_has_known_pose_and_base_yaw_rotation():
    q = np.zeros((2, 7))
    q[1, 0] = np.pi/2
    # This task has a .20-m rigid tool: .333 + .316 + .384 - .20 = .833.
    np.testing.assert_allclose(_tcp_positions(q), [[.088, 0, .833], [0, .088, .833]], atol=1e-12, rtol=0)


def test_both_engine_saved_episode_contracts(valid):
    meta, arrays, spec = valid
    result = audit_episode(meta, arrays, spec)
    assert result["passed"] and all(result["checks"].values())
    assert result["transitions"] == 120 and result["physics_steps"] == 1440
    assert result["lineage"] is None
    assert "not independently replayed" in result["limitations"][0]


@pytest.mark.parametrize("mutation", ["scene", "clock", "substeps", "render_steps", "tcp", "commands",
    "reward", "height", "speed", "displacement", "quality", "quaternion", "precision", "terminal", "rgb", "engine", "method", "plan", "split"])
def test_self_consistent_accepted_flag_cannot_hide_tampering(valid, mutation):
    original, saved, original_spec = valid
    meta, arrays, spec = copy.deepcopy(original), {key: value.copy() for key, value in saved.items()}, copy.deepcopy(original_spec)
    if mutation == "scene": meta["provenance"]["scene"]["friction"] = .7
    elif mutation == "clock": arrays["sim_time_ns"][20] += 1
    elif mutation == "substeps": meta["provenance"]["physics_steps"] = meta["quality"]["physics_steps"] = 1439
    elif mutation == "render_steps": meta["provenance"]["render_physics_steps"] = meta["quality"]["render_physics_steps"] = 1
    elif mutation == "tcp": arrays["state__tcp_position_m"][20, 0] += .01
    elif mutation == "commands": arrays["command__joint_position_target_rad"][20, 0] += .3
    elif mutation == "reward": arrays["rewards"][20] += .01
    elif mutation == "height": arrays["state__cube_position_m"][-1, 2] = .2
    elif mutation == "speed": arrays["state__cube_velocity_m_s"][-1, 0] = .2
    elif mutation == "displacement": arrays["state__cube_position_m"][:] = arrays["state__cube_position_m"][-1]
    elif mutation == "quality": meta["quality"]["goal_distance_m"] += .1
    elif mutation == "quaternion": arrays["state__cube_quaternion_wxyz"][20] *= 2
    elif mutation == "precision": arrays["command__joint_position_target_rad"] = arrays["command__joint_position_target_rad"].astype(np.float32)
    elif mutation == "terminal": arrays["terminated"][-1] = False
    elif mutation == "rgb": arrays["obs__rgb_overview"][20] = 0
    elif mutation == "engine": meta["provenance"]["physics_owner"] = "fabricated"
    elif mutation == "method": meta["provenance"]["method"] = "DEMO_AUGMENT"
    elif mutation == "plan": meta["provenance"]["plan_sha256"] = "other"
    else: meta["split"] = "TEST"
    assert meta["quality"]["accepted"] is True
    with pytest.raises(ValueError):
        audit_episode(meta, arrays, spec)


@pytest.fixture
def augmented(tmp_path):
    spec = _spec()
    original, arrays = _episode(spec)
    path = write_episode(tmp_path / "raw", original["candidate_id"], arrays, original)
    manifest = publish_dataset(tmp_path / "raw", tmp_path, {"id": "source", "status": "READY", "task_id": TASK_ID}, [path])
    original, arrays = read_episode(tmp_path / "source", path)
    spec = _spec(method="DEMO_AUGMENT", source={"dataset_id": "source", "directory": "/copied/frozen/source", "manifest": manifest})
    meta, transformed = _episode(spec, (original, arrays))
    return meta, transformed, spec, tmp_path / "source"


def test_augmentation_checks_frozen_copy_and_exact_object_frame_transform(augmented):
    meta, arrays, spec, directory = augmented
    result = audit_episode(meta, arrays, spec, source_directory=directory)
    assert result["lineage"]["exact_object_frame_retargeting"]
    assert result["lineage"]["source_arrays_checksum_verified"]
    assert result["lineage"]["source_family_id"] == "family-source"


@pytest.mark.parametrize("mutation", ["source_sha", "family", "source_split", "source_bytes", "source_manifest", "transform", "delta", "source_engine"])
def test_augmentation_rejects_lineage_and_retarget_tampering(augmented, mutation):
    meta, arrays, spec, directory = augmented
    if mutation == "source_sha": meta["provenance"]["source_episode_sha256"] = "other"
    elif mutation == "family": meta["source_family_id"] = "unrelated"
    elif mutation == "source_split": meta["split"] = spec["request"]["split"] = "TEST"
    elif mutation == "source_bytes":
        with (directory / "episodes/candidate-000000.npz").open("ab") as stream:
            stream.write(b"tampered")
    elif mutation == "source_manifest": spec["source"]["manifest"]["episodes"][0]["sha256"] = "other"
    elif mutation == "transform": arrays["command__ee_target_world_m"][20, 0] += 1e-12
    elif mutation == "delta": meta["provenance"]["source_object_translation_delta_m"] += .01
    else: spec["recipe"]["backend_id"] = meta["provenance"]["backend_id"] = "isaacsim"
    with pytest.raises(ValueError):
        audit_episode(meta, arrays, spec, source_directory=directory)


def test_missing_arrays_and_bad_candidate_are_rejected(valid):
    original, arrays, spec = valid
    meta = copy.deepcopy(original)
    meta["candidate_id"] = "candidate-999999"
    with pytest.raises(ValueError, match="candidate index"):
        audit_episode(meta, arrays, spec)
    with pytest.raises(ValueError):
        audit_episode(original, {key: value for key, value in arrays.items() if key != "state__cube_velocity_m_s"}, spec)


def test_capture_source_may_add_device_fields_but_cannot_change_shared_semantics(valid):
    original, arrays, spec = valid
    meta = copy.deepcopy(original)
    meta["profile"]["commands"]["command__device_sequence"] = "accepted device packet sequence"
    meta["profile"]["numeric_storage"] = "native measurement precision"
    assert _saved_physics(meta, arrays, source=True)["transitions"] == 120
    with pytest.raises(ValueError, match="task/profile"):
        audit_episode(meta, arrays, spec)
    meta["profile"]["world_frame"] = "left-handed centimetres"
    with pytest.raises(ValueError, match="task/profile"):
        _saved_physics(meta, arrays, source=True)


@pytest.mark.parametrize("field", ["kp", "kd"])
def test_physx_gains_must_match_the_measured_radian_contract(field):
    spec = _spec("isaacsim")
    meta, arrays = _episode(spec)
    meta["provenance"]["measured_physx_pd_gains"][field][0][0] *= .01745
    with pytest.raises(ValueError, match="PhysX measured"):
        audit_episode(meta, arrays, spec)
