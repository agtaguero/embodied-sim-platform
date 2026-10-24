"""Native-asset task ports with explicit engine-specific execution evidence."""
from __future__ import annotations

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, generation_loop
from .task import CONTROL_DT, JOINTS, scene, success


def profile(backend):
    return {"benchmark_id": "maniskill", "task_id": "PushCube-v1", "backend_id": backend,
            "robot_id": "panda", "control_mode": "pd_joint_pos", "control_hz": 20,
            "task_variant": "native_asset_port.v1", "official_benchmark_score": False,
            "world_frame": "right-handed Z-up, original table surface z=0, metres",
            "quaternion_order": "wxyz", "observation_fields": {
                "qpos": {"joint_order": JOINTS, "units": "7 arm rad + 2 finger m"},
                "qvel": {"joint_order": JOINTS, "units": "7 arm rad/s + 2 finger m/s"},
                "rgb_base_camera": {"shape": [128, 128, 3], "dtype": "uint8", "meaning": "native engine measured RGB"}},
            "command_fields": {
                "environment_action": {"joint_order": JOINTS[:7] + ["gripper_mimic_normalized"],
                    "mode": "absolute_joint_position", "units": "7 rad + normalized gripper [-1,1]"},
                "joint_drive_target": {"joint_order": JOINTS, "units": "7 rad + 2 m", "meaning": "actual drive targets after native gripper mapping"},
                "ee_target_world_m": {"units": "m", "meaning": "requested Cartesian planner position"}},
            "reward": "negative measured cube XY distance to goal, port diagnostic reward",
            "timing": "state t, submitted command t, 5 physics steps at 100 Hz, state t+1",
            "success": "exact source predicate: cube XY goal distance <0.1m and cube z<0.025m",
            "limitations": "Original task assets/initial-state support/control units/predicate; engine solver, planner and rendering differ. Not official benchmark evaluation."}


def generate(spec, output_dir, emit):
    from .mujoco_engine import MujocoEngine
    if spec["recipe"]["backend_id"] != "mujoco":
        raise ValueError("MuJoCo task provider requires the MuJoCo binding")
    return generate_with_engine(spec, output_dir, emit, MujocoEngine)


def generate_with_engine(spec, output_dir, emit, engine_factory):
    """Trusted Python engine factory; requests never specify an import path."""
    recipe, request, execution = spec["recipe"], spec["request"], spec["execution"]
    backend = recipe["backend_id"]
    if (recipe["task_id"] != "PushCube-v1" or recipe["robot_id"] != "panda"
            or recipe["control_mode"] != "pd_joint_pos" or recipe["method"] != "SCRIPT_PLANNER"
            or backend not in {"mujoco", "isaacsim"}):
        raise ValueError("Native task port binding is not implemented")

    def run_candidate(index, seed, deadline, remaining_bytes):
        settings = scene(seed)
        engine = None
        buffer = EpisodeBuffer(request["max_steps"], remaining_bytes, deadline)
        try:
            engine = engine_factory(execution["native_port_asset_root"], settings,
                                    execution["native_port_asset_sha256"], rgb=True)
            initial_frame = engine.frame()
            if success(initial_frame["state__cube_pose_world_wxyz"][:3], settings["goal_position_m"]):
                raise CandidateStop("already_successful_initial_state")
            buffer.reset(initial_frame)
            qpos = np.asarray(settings["initial_qpos"])
            initial_tcp = engine.state()["state__tcp_position_world_m"]
            cube, goal = np.asarray(settings["cube_position_m"]), np.asarray(settings["goal_position_m"])
            reach, finish = cube + [-.05, 0, 0], goal + [-.12, 0, 0]
            reached = False
            # Source expert sequence: close, reach behind cube, push towards goal.
            # This port uses bounded Cartesian IK and interpolation, not mplib.
            for phase in range(3):
                if phase == 0:
                    targets = np.tile(initial_tcp, (15, 1))
                elif phase == 1:
                    targets = np.linspace(engine.state()["state__tcp_position_world_m"], reach, 100)
                else:
                    targets = np.linspace(reach, finish, 80)
                for target in targets:
                    buffer.check()
                    if phase:
                        qpos = engine.solve(target, qpos)
                    action = np.r_[qpos[:7], -1.]
                    drives = engine.step(action)
                    frame = engine.frame()
                    reached = success(frame["state__cube_pose_world_wxyz"][:3], goal)
                    reward = -float(np.linalg.norm(frame["state__cube_pose_world_wxyz"][:2] - goal[:2]))
                    buffer.append({"command__environment_action": action,
                                   "command__joint_drive_target": drives,
                                   "command__ee_target_world_m": target,
                                   "command__phase": np.asarray(phase, dtype=np.int32)},
                                  frame, reward, reached, False, round((buffer.steps+1)*CONTROL_DT*1e9))
                    if reached:
                        break
                if reached:
                    break
            if not reached:
                raise CandidateStop("ported_native_task_predicate_failed")
            arrays = buffer.finish()
            rgb = arrays["obs__rgb_base_camera"]
            if rgb.dtype != np.uint8 or rgb.shape != (buffer.steps+1, 128, 128, 3) or rgb.std() <= 1:
                raise CandidateStop("native_port_rgb_invalid")
            quality = {"native_success": True, "complete_episode": True, "steps": buffer.steps,
                       "native_success_definition": profile(backend)["success"], "official_benchmark_score": False,
                       "initial_state_success": False, "finite": True, "reward_available": True,
                       "rgb_frames": len(rgb), "rgb_valid": True}
            provenance = {**engine.provenance, "provider": recipe["provider"], "backend_id": backend,
                          "robot_id": "panda", "control_mode": "pd_joint_pos", "scene": settings,
                          "task_variant": "native_asset_port.v1", "native_source_version": "ManiSkill 3.0.1",
                          "native_port_asset_sha256": execution["native_port_asset_sha256"],
                          "planner": "source close/reach/push sequence; port-local bounded Jacobian IK/interpolation"}
            return arrays, profile(backend), quality, provenance
        finally:
            if engine is not None:
                engine.close()
    return generation_loop(spec, output_dir, emit, run_candidate)
