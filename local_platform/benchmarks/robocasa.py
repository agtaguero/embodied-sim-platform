"""RoboCasa PandaOmron arm-only VLA control with explicit base/torso holds."""
from __future__ import annotations

from pathlib import Path

from .base import (NativeAdapter, NativeStep, osc_input_from_physical, observation_envelope,
                   semantic_command, execution_info)


class RoboCasaAdapter(NativeAdapter):
    action_frame = "robot_base"
    reference_point = "gripper0_right_grip_site"
    def __init__(self, spec, plan, protocol, output_dir):
        super().__init__(spec, plan, protocol, output_dir)
        from local_platform.runners import robocasa as native
        self.native = native
        self.task = next(t for t in native.catalog("robocasa")["tasks"] if t["id"] == spec["task"])
        self.identity = native.source_identity(spec.get("source_path"))
        native._activate(Path(self.identity["source_path"]))
        self.versions = native.versions("robocasa", "robosuite", "mujoco", "numpy")
        self.robot_id = plan.get("robot_id") or "PandaOmron"
        if self.robot_id != "PandaOmron":
            raise ValueError("RoboCasa bridge requires native PandaOmron")
        self.details = {"source": self.identity, "suite": self.task["suite"], "robot": self.robot_id,
            "controller": "native PandaOmron HYBRID_MOBILE_BASE / arm OSC_POSE",
            "uncommanded_actuators": "base velocity zero; torso holds measured current position",
            "dataset_split": spec.get("dataset_split", "target"), "timing_mode": "fixed_control_step",
            "success_definition": "Native RoboCasa _check_success after every executed command"}

    def reset(self, seed, episode):
        from robocasa.utils.env_utils import create_env
        self.close()
        self.env = create_env(self.task["native_id"], robots=self.robot_id, seed=seed,
            split=self.spec.get("dataset_split", "target"),
            camera_names=["robot0_agentview_left", "robot0_eye_in_hand"],
            camera_heights=256, camera_widths=256, horizon=self.spec["max_steps"])
        self.obs = self.env.reset()
        if self.obs is None:
            self.env.sim.forward()
            self.obs = self.env._get_observations(force_update=True)
        self.robot = self.env.robots[0]
        self.composite = self.robot.composite_controller
        self.arm_key = "right"
        self.arm = self.composite.part_controllers[self.arm_key]
        if self.arm.ref_name != self.reference_point:
            raise ValueError("RoboCasa native end-effector reference site differs from its binding")
        if self.arm.input_type != "delta" or self.arm.input_ref_frame != "base" or self.arm.control_dim != 6:
            raise ValueError("RoboCasa native arm controller differs from registered delta pose bridge")
        keys = list(self.composite.grippers)
        self.gripper_key = next((key for key in keys if key.startswith(self.arm_key)), None)
        if self.gripper_key is None:
            raise ValueError("No native PandaOmron gripper action mapping")
        self.time_origin = float(self.env.sim.data.time)
        self.steps = 0
        self.details["control_frequency_hz"] = float(self.env.control_freq)
        self.episode_metadata = {}
        return self.observation()

    def observation(self):
        import numpy as np
        from scipy.spatial.transform import Rotation
        self.composite.update_state()
        self.arm.update(force=True)
        pose = self.arm.goal_origin_to_eef_pose()
        world_from_base = np.eye(4)
        world_from_base[:3, 3] = self.arm.origin_pos
        world_from_base[:3, :3] = self.arm.origin_ori
        qpos = self.env.sim.data.qpos[self.robot._ref_gripper_joint_pos_indexes[self.arm_key]]
        language = self.env.get_ep_meta().get("lang") or self.task["name"]
        return observation_envelope(images={
            "robot0_agentview_left": {"data": self.obs["robot0_agentview_left_image"][::-1].copy(), "role": "front", "orientation": "upright"},
            "robot0_eye_in_hand": {"data": self.obs["robot0_eye_in_hand_image"][::-1].copy(), "role": "wrist", "orientation": "upright"}},
            position=pose[:3, 3], quaternion=Rotation.from_matrix(pose[:3, :3]).as_quat(),
            frame=self.action_frame, reference_point=self.reference_point,
            gripper_open=float(np.clip(np.abs(qpos).mean() / .04, 0, 1)), world_from_robot_base=world_from_base,
            instruction=language, provenance={"benchmark": "robocasa", "robot": self.robot_id,
                "controlled_arm": self.arm_key, "position_site": self.arm.ref_name, "orientation_site": self.arm.ref_name,
                "base_site": f"{self.arm.naming_prefix}{self.arm.part_name}_center"})

    def step(self, semantic_action):
        import numpy as np
        command = semantic_command(semantic_action, frame=self.action_frame, reference_point=self.reference_point)
        physical = np.asarray([*command["delta_position"], *command["delta_rotation"]])
        arm_action = osc_input_from_physical(self.arm, physical)
        values = {self.arm_key: arm_action,
                  self.gripper_key: np.asarray([command["gripper_direction"]]), "base_mode": -1}
        for key, controller in self.composite.part_controllers.items():
            if key in values:
                continue
            if key not in {"base", "torso"}:
                raise ValueError(f"RoboCasa bridge cannot hold unknown actuator group: {key}")
            if key == "base" or getattr(controller, "input_type", None) == "delta":
                values[key] = np.zeros(controller.control_dim)
            elif getattr(controller, "input_type", None) == "absolute":
                controller.update(force=True)
                values[key] = np.asarray(controller.joint_pos).copy()
            else:
                raise ValueError(f"Unrecognized native {key} controller semantics")
        action = np.asarray(self.composite.create_action_vector(values), dtype=np.float32)
        low, high = self.env.action_spec
        if action.shape != np.asarray(low).shape or not np.isfinite(action).all():
            raise RuntimeError("RoboCasa action does not match its native composite layout")
        clipped = bool(np.any(physical < self.arm.output_min) or np.any(physical > self.arm.output_max)
                       or np.any(action < low) or np.any(action > high))
        action = np.clip(action, low, high).astype(np.float32)
        self.obs, reward, done, info = self.env.step(action)
        self.steps += 1
        success = bool(self.env._check_success())
        elapsed = float(self.env.sim.data.time) - self.time_origin
        return NativeStep(float(reward), success, bool(done) or success, False, action, elapsed,
            round(elapsed / self.env.model_timestep), execution_info(command, clipped=clipped,
                conversion={"arm": "native OSC physical delta inverse scaling", "gripper": "native close/open/hold direction",
                            "zero_rotation_keeps_native_goal": False, "rotation_reference": "measured_orientation"},
                **info))
