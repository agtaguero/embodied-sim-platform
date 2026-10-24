"""Simpler native Google/WidowX observation and physical EE-control bridge."""
from __future__ import annotations

import copy
from pathlib import Path

from .base import (NativeAdapter, NativeStep, rgb, pose_xyzw, vector, simple_arm_command,
                   observation_envelope, sapien_pose_matrix, semantic_command, gripper_target,
                   controller_bounds, inverse_linear, execution_info)


class SimplerAdapter(NativeAdapter):
    action_frame = "robot_base"
    def __init__(self, spec, plan, protocol, output_dir):
        super().__init__(spec, plan, protocol, output_dir)
        from local_platform.runners import simpler as native
        from local_platform.runners.robocasa import catalog, versions
        self.native = native
        self.task = next(t for t in catalog("simpler")["tasks"] if t["id"] == spec["task"])
        identity = native.source_identity(spec.get("source_path"))
        native._activate(Path(identity["source_path"]))
        import gymnasium as gym
        self.preset = native.protocol_preset(spec.get("simpler_preset"), self.task)
        kwargs = copy.deepcopy(self.preset["env_kwargs"] if self.preset else self.task["env_kwargs"])
        kwargs.update(obs_mode="rgbd", prepackaged_config=self.task["prepackaged_config"] and self.preset is None)
        if self.preset:
            from simpler_env.utils.env.env_builder import get_robot_control_mode
            kwargs["control_mode"] = get_robot_control_mode(kwargs["robot"], "registered_model")
            kwargs["max_episode_steps"] = self.preset["max_episode_steps"]
            if kwargs.get("rgb_overlay_path"):
                kwargs["rgb_overlay_path"] = str(Path(identity["source_path"]) / kwargs["rgb_overlay_path"])
        elif not self.task["prepackaged_config"]:
            if plan.get("robot_id"):
                kwargs["robot"] = plan["robot_id"]
            if plan.get("control_mode"):
                kwargs["control_mode"] = plan["control_mode"]
        self.env = gym.make(self.task["native_id"], **kwargs)
        self.versions = versions("sapien", "gymnasium", "numpy")
        self.details = {"source": identity, "suite": self.task["suite"], "native_task_id": self.task["native_id"],
            "robot": plan.get("robot_id"), "simpler_preset": spec.get("simpler_preset"),
            "timing_mode": "fixed_control_step", "success_definition": "Native Simpler info.success",
            "camera_source": "native Simpler observation camera; missing wrist handled by frozen observation binding"}

    def reset(self, seed, episode):
        options, index, count = self.native.protocol_reset(self.preset["reset_grid"], seed) if self.preset else ({}, None, None)
        self.obs, self.info = self.env.reset(seed=seed, options=copy.deepcopy(options))
        native = self.env.unwrapped
        self.controller = native.agent.controller
        self.arm, self.gripper = self.controller.controllers["arm"], self.controller.controllers["gripper"]
        self.reference_point = self.arm.config.ee_link
        self.robot_id = str(getattr(native, "robot_uid", getattr(native, "robot", self.plan.get("robot_id", ""))))
        if self.robot_id != self.plan["robot_id"] or native.agent.control_mode != self.plan["control_mode"]:
            raise RuntimeError(f"Native Simpler robot/controller {self.robot_id!r}/{native.agent.control_mode!r} "
                               f"differs from binding {self.plan['robot_id']!r}/{self.plan['control_mode']!r}")
        # The registered native agent class is more reliable than task aliases.
        name = type(native.agent).__name__.lower()
        self.google = "google" in name or "google" in self.robot_id
        if not self.google and "widow" not in name and "widow" not in self.robot_id:
            raise ValueError("Simpler bridge supports only the native Google Robot and WidowX")
        self.steps, self.frequency = 0, float(native.control_freq)
        self.details.update(control_frequency_hz=self.frequency, controller=native.agent.control_mode,
                            gripper_mapping="Google target delta: positive closes; WidowX absolute: positive opens")
        self.episode_metadata = {"protocol_grid_index": index, "protocol_grid_count": count}
        return self.observation()

    def observation(self):
        import numpy as np
        from simpler_env.utils.env.observation_utils import get_image_from_maniskill2_obs_dict
        position, quaternion = pose_xyzw(self.arm.ee_pose_at_base)
        qpos = float(vector(self.gripper.qpos)[0])
        # Pinned Google finger qpos: 0 open → 1.3 closed. WidowX: .015 closed
        # → .037 open. These are the native embodiment conventions, not Panda.
        openness = 1 - qpos / 1.3 if self.google else (qpos - .015) / (.037 - .015)
        camera = self.preset.get("observation_camera") if self.preset else None
        image = get_image_from_maniskill2_obs_dict(self.env.unwrapped, self.obs, camera_name=camera)
        return observation_envelope(images={"front": {"data": rgb(image), "role": "front", "orientation": "upright"}},
            position=position, quaternion=quaternion, frame=self.action_frame, reference_point=self.reference_point,
            gripper_open=float(np.clip(openness, 0, 1)), world_from_robot_base=sapien_pose_matrix(self.arm.articulation.pose),
            instruction=self.env.unwrapped.get_language_instruction(), provenance={"benchmark": "simpler",
                "robot": self.robot_id, "controlled_arm": "right", "position_link": self.arm.config.ee_link,
                "orientation_link": self.arm.config.ee_link, "base_source": "native controller articulation.pose",
                "wrist_camera": {"available": False, "reason": "Native registered embodiment supplies a task camera only"}})

    def step(self, semantic_action):
        import numpy as np
        command = semantic_command(semantic_action, frame=self.action_frame, reference_point=self.reference_point)
        arm = simple_arm_command(self.arm, command)
        grip_clipped = False
        if self.google:
            if not self.gripper.config.use_delta:
                raise ValueError("Google Robot gripper must use native delta control")
            # Its positive physical joint delta closes; zero keeps the native target.
            grip = np.asarray([command["gripper_direction"]], dtype=np.float32)
        else:
            if self.gripper.config.use_delta:
                raise ValueError("WidowX gripper must use native absolute position control")
            low, high = controller_bounds(self.gripper)
            current = np.full(low.shape, vector(self.gripper.qpos).mean(), dtype=np.float64)
            target = gripper_target(command["gripper_direction"], current, low, high)
            grip_clipped = bool(np.any(target < low) or np.any(target > high))
            grip = inverse_linear(target, low, high) if self.gripper.config.normalize_action else target
        mapping = self.controller.controllers
        if set(mapping) != {"arm", "gripper"}:
            raise ValueError("Simpler native controller has unmapped actuators")
        actions = {"arm": arm, "gripper": grip}
        action = np.asarray(self.controller.from_action_dict(actions), dtype=np.float32)
        if action.shape != self.env.action_space.shape or not np.isfinite(action).all():
            raise RuntimeError("Simpler controller returned an invalid action layout")
        low, high = self.env.action_space.low, self.env.action_space.high
        clipped = bool(grip_clipped or np.any(action < low) or np.any(action > high))
        action = np.clip(action, low, high).astype(np.float32)
        self.obs, reward, terminated, truncated, self.info = self.env.step(action)
        self.steps += 1
        if "success" not in self.info:
            raise RuntimeError("Native Simpler task supplies no success predicate")
        native = self.env.unwrapped
        physics_steps = self.steps * int(round(float(native.sim_freq) / self.frequency))
        return NativeStep(float(reward), bool(self.info["success"]), bool(terminated), bool(truncated), action,
            self.steps / self.frequency, physics_steps, execution_info(command, clipped=clipped,
                conversion={"gripper": "native direction delta" if self.google else "absolute endpoints; zero holds measured qpos",
                            "gripper_target_clipped": grip_clipped}))
