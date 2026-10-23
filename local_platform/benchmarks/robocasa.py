"""RoboCasa PandaOmron arm-only VLA control with explicit base/torso holds."""
from __future__ import annotations

from pathlib import Path

from .base import NativeAdapter, NativeStep, inverse_linear


class RoboCasaAdapter(NativeAdapter):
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
        self.arm.update(force=True)
        pose = self.arm.goal_origin_to_eef_pose()
        qpos = self.env.sim.data.qpos[self.robot._ref_gripper_joint_pos_indexes[self.arm_key]]
        language = self.env.get_ep_meta().get("lang") or self.task["name"]
        return {"images": {"front": self.obs["robot0_agentview_left_image"][::-1].copy(),
                            "wrist": self.obs["robot0_eye_in_hand_image"][::-1].copy()},
            "image_orientation": "upright", "ee_position": np.asarray(pose[:3, 3], dtype=np.float32),
            "ee_quaternion": Rotation.from_matrix(pose[:3, :3]).as_quat().astype(np.float32),
            "gripper_open": float(np.clip(np.abs(qpos).mean() / .04, 0, 1)), "instruction": language}

    def step(self, command, source_action):
        import numpy as np
        physical = np.asarray([*command["delta_position"], *command["delta_rotation"]])
        normalized = inverse_linear(physical, self.arm.output_min, self.arm.output_max)
        arm_action = self.arm.input_min + (normalized + 1) * (self.arm.input_max - self.arm.input_min) / 2
        values = {self.arm_key: arm_action,
                  self.gripper_key: np.asarray([1 - 2 * command["gripper_open"]]), "base_mode": -1}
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
        action = np.clip(action, low, high)
        self.obs, reward, done, info = self.env.step(action)
        self.steps += 1
        success = bool(self.env._check_success())
        elapsed = float(self.env.sim.data.time) - self.time_origin
        return NativeStep(float(reward), success, bool(done) or success, False, action, elapsed,
            round(elapsed / self.env.model_timestep), info)
