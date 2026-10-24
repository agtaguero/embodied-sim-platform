"""RoboTwin native EE planner bridge; one VLA command per physical trajectory."""
from __future__ import annotations

import os
from pathlib import Path
import random

from .base import (NativeAdapter, NativeStep, rgb, observation_envelope, sapien_pose_matrix,
                   semantic_command, gripper_target, execution_info)


def measured_gripper_open(robot, arm):
    """Invert native set_gripper using actual articulation qpos, not targets."""
    import numpy as np
    entity = getattr(robot, arm + "_entity")
    active = entity.get_active_joints()
    qpos = np.asarray(entity.get_qpos())
    lower, upper = getattr(robot, arm + "_gripper_scale")
    if upper == lower:
        raise ValueError("RoboTwin gripper scale has zero range")
    for joint, multiplier, offset in getattr(robot, arm + "_gripper"):
        if joint in active and multiplier != 0:
            unscaled = (qpos[active.index(joint)] - offset) / multiplier
            return float(np.clip((unscaled - lower) / (upper - lower), 0, 1))
    raise ValueError("RoboTwin embodiment has no readable physical gripper joint")


def execute_with_planning_feedback(robot, execute):
    """Observe native planner returns without changing their decisions or trajectories."""
    planning, originals = {}, {}
    try:
        for arm in ("left", "right"):
            name = f"{arm}_plan_path"
            original = getattr(robot, name)
            originals[name] = (original, name in vars(robot))

            def observed(*args, _arm=arm, _original=original, **kwargs):
                result = _original(*args, **kwargs)
                status = str(result.get("status", "MISSING_STATUS")) if isinstance(result, dict) else "INVALID_RESULT"
                entry = {"status": status, "accepted": status == "Success"}
                if isinstance(result, dict):
                    if "position" in result:
                        entry["trajectory_points"] = len(result["position"])
                    for key in ("message", "error", "reason"):
                        if result.get(key) is not None:
                            entry[key] = str(result[key])[:1000]
                planning[_arm] = entry
                return result

            setattr(robot, name, observed)
        execute()
    finally:
        for name, (original, owned) in originals.items():
            if owned:
                setattr(robot, name, original)
            else:
                delattr(robot, name)
    if set(planning) != {"left", "right"}:
        raise RuntimeError("Native RoboTwin command did not report both planner decisions")
    return planning


class RoboTwinAdapter(NativeAdapter):
    action_frame = "world"
    def __init__(self, spec, plan, protocol, output_dir):
        super().__init__(spec, plan, protocol, output_dir)
        from local_platform.runners import robotwin as native
        from local_platform.runners.robocasa import catalog, versions
        self.native = native
        self.task = next(t for t in catalog("robotwin")["tasks"] if t["id"] == spec["task"])
        identity = native.source_identity(spec.get("source_path"))
        self.source = Path(identity["source_path"])
        reason = native.asset_reason(self.source, self.task, spec.get("robotwin_task_config", "clean"))
        if reason:
            raise RuntimeError(reason)
        native._activate(self.source)
        # Configuration helper checks the old smoke-test qpos interface. Its
        # task/robot/camera configuration is also native for take_action(..., ee).
        self.args, self.robot_id = native._configuration(self.source, dict(spec, robot_id=plan["robot_id"], control_mode=None))
        self.native_class = native._native_class(self.source, self.task["native_id"])
        self.active_arm = plan.get("controlled_arm", plan.get("target", {}).get("active_arm", "left"))
        if self.active_arm not in {"left", "right"}:
            raise ValueError("RoboTwin requires a named active left or right arm")
        self.reference_point = f"native_{self.active_arm}_ee_reference"
        self.previous_cwd = Path.cwd()
        self.versions = versions("sapien", "mplib", "nvidia-curobo", "torch", "numpy")
        self.details = {"source": identity, "suite": self.task["suite"], "robot": self.robot_id,
            "task_config": spec.get("robotwin_task_config", "clean"), "controlled_arm": self.active_arm,
            "controller": "native take_action(action_type=ee), absolute world pose wxyz",
            "uncommanded_actuators": "other arm target holds its episode-initial native EE pose and gripper",
            "timing_mode": "event_driven_native_trajectory", "control_frequency_hz": None,
            "reward_available": False, "instruction_source": "registered native task name",
            "gripper_observation_source": "actual articulation joint qpos, inverse native multiplier/offset and gripper scale",
            "success_definition": "Native eval_success/check_success after each executed trajectory"}

    def reset(self, seed, episode):
        import numpy as np
        if self.env is not None:
            self.env.close_env(clear_cache=True)
        os.chdir(self.source)
        self.env = self.native_class()
        random.seed(seed)
        np.random.seed(seed)
        self.env.setup_demo(now_ep_num=episode, seed=seed, is_test=True, **self.args)
        self.env.scene = self.native._CountingScene(self.env.scene)
        self.env.step_lim = self.spec["max_steps"]
        self.env.set_instruction(self.task["name"])
        self.obs = self.env.get_obs()
        other = "right" if self.active_arm == "left" else "left"
        self.held_pose = np.asarray(self.obs["endpose"][f"{other}_endpose"], dtype=np.float32).copy()
        self.held_grip = measured_gripper_open(self.env.robot, other)
        self.steps = 0
        self.episode_metadata = {"reward_available": False}
        return self.observation()

    def observation(self):
        import numpy as np
        pose = np.asarray(self.obs["endpose"][f"{self.active_arm}_endpose"])
        cameras = self.obs["observation"]
        images = {"head_camera": {"data": rgb(cameras["head_camera"]["rgb"]), "role": "front", "orientation": "upright"}}
        # RoboTwin's registered cameras are left_camera/right_camera.
        name = f"{self.active_arm}_camera"
        if name in cameras and "rgb" in cameras[name]:
            images[name] = {"data": rgb(cameras[name]["rgb"]), "role": "wrist", "orientation": "upright"}
        entity = getattr(self.env.robot, self.active_arm + "_entity")
        return observation_envelope(images=images, position=pose[:3], quaternion=pose[[4, 5, 6, 3]],
            frame=self.action_frame, reference_point=self.reference_point,
            gripper_open=measured_gripper_open(self.env.robot, self.active_arm),
            world_from_robot_base=sapien_pose_matrix(entity.get_root_pose()),
            instruction=self.env.get_instruction() or self.task["name"], provenance={"benchmark": "robotwin",
                "robot": self.robot_id, "controlled_arm": self.active_arm,
                "native_end_link": getattr(self.env.robot, self.active_arm + "_ee_name"),
                "reference_transform": "native Robot._trans_endpose(is_endpose=False), including global/delta rotations and gripper_bias-0.12 offset",
                "base_source": f"{self.active_arm}_entity.get_root_pose()"})

    def step(self, semantic_action):
        import numpy as np
        from local_platform.integration.processors import compose_delta_pose
        command = semantic_command(semantic_action, frame=self.action_frame, reference_point=self.reference_point)
        endpose = self.obs["endpose"]
        values = {}
        for arm in ("left", "right"):
            pose = np.asarray(endpose[f"{arm}_endpose"], dtype=np.float32)
            grip = float(endpose[f"{arm}_gripper"])
            if arm == self.active_arm:
                position, quaternion = compose_delta_pose(pose[:3], pose[[4, 5, 6, 3]],
                    command["delta_position"], command["delta_rotation"], frame="world")
                pose = np.asarray([*position, quaternion[3], *quaternion[:3]], dtype=np.float32)
                current = measured_gripper_open(self.env.robot, arm)
                grip = float(gripper_target(command["gripper_direction"], current, 0., 1.))
            else:
                pose, grip = self.held_pose.copy(), self.held_grip
            values[arm] = np.asarray([*pose, grip], dtype=np.float32)
        action = np.concatenate([values["left"], values["right"]])
        before = self.env.scene.steps
        planning = execute_with_planning_feedback(self.env.robot, lambda: self.env.take_action(action, action_type="ee"))
        self.obs = self.env.get_obs()
        self.steps += 1
        if self.env.scene.steps <= before:
            raise RuntimeError("RoboTwin accepted no native physical steps for the model command")
        success = bool(self.env.eval_success) or bool(self.env.check_success())
        elapsed = self.env.scene.steps * float(self.env.scene.get_timestep())
        accepted = planning[self.active_arm]["accepted"]
        info = execution_info(command, planning=planning, physics_steps_this_command=self.env.scene.steps - before,
            conversion={"gripper": "absolute endpoints; zero holds measured opening"})
        info.update(action_accepted=accepted, action_rejected=not accepted, acceptance_scope="native_active_arm_planner",
                    arm_execution="planned_trajectory" if accepted else "native_hold_after_planning_rejection")
        return NativeStep(0., success, success, False, action, elapsed, self.env.scene.steps, info)

    def close(self):
        try:
            if self.env is not None:
                self.env.close_env(clear_cache=True)
                self.env = None
        finally:
            os.chdir(self.previous_cwd)
