"""ManiSkill native single-arm EE execution, with camera/readback fallbacks."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import os
from pathlib import Path

from .base import (NativeAdapter, NativeStep, array, vector, scalar, rgb, pose_xyzw,
                   controller_bounds, inverse_linear, hold_controller, maniskill_arm_command)


class ManiSkillAdapter(NativeAdapter):
    stop_on_success = False

    def __init__(self, spec, plan, protocol, output_dir):
        super().__init__(spec, plan, protocol, output_dir)
        from local_platform.runners import maniskill as native
        self.native = native
        self.task = native.task_metadata(spec["task"])
        self.robot_id = plan["robot_id"]
        if self.robot_id not in {"panda", "panda_wristcam", "fetch"}:
            raise ValueError("No registered ManiSkill controller bridge for this robot")
        os.environ.setdefault("MS_ASSET_DIR", str(native.ASSET_ROOT))
        os.environ.setdefault("MPLCONFIGDIR", str(native.ROOT / ".cache/matplotlib"))
        assets = Path(os.environ["MS_ASSET_DIR"])
        missing = native.missing_assets(self.task, assets, self.robot_id)
        if missing:
            raise RuntimeError("Missing native ManiSkill assets: " + ", ".join(missing))
        import gymnasium as gym
        import mani_skill.envs  # noqa: F401
        import torch
        from mani_skill.utils.registration import REGISTERED_ENVS
        from mani_skill.utils import download_asset
        if importlib.metadata.version("mani-skill") != native.VERSION:
            raise RuntimeError("ManiSkill runtime differs from the pinned catalog")
        native._verify_native_task(self.task, REGISTERED_ENVS[self.task["native_id"]])
        for package in self.task.get("required_packages", []):
            if importlib.util.find_spec(package) is None:
                raise RuntimeError(f"Missing native ManiSkill dependency: {package}")
        torch.set_num_threads(1)
        self.cuda = torch.cuda.is_available()
        # state_dict + an actual native render camera also works with CPU torch;
        # sensor RGB tensors themselves require CUDA-enabled torch in this version.
        options = dict(spec, robot_id=self.robot_id, control_mode=plan["control_mode"], observation_mode="state_dict")
        kwargs = native._make_kwargs(self.task, options, True, self.cuda)
        if kwargs["sim_backend"] == "physx_cuda":
            native._enable_gpu_physics(assets)
        previous_prompt = download_asset.prompt_yes_no
        def reject_download(message):
            raise RuntimeError(f"Missing native ManiSkill asset: {message}")
        download_asset.prompt_yes_no = reject_download
        try:
            self.env = gym.make(self.task["native_id"], **kwargs)
        finally:
            download_asset.prompt_yes_no = previous_prompt
        self.versions = {n: importlib.metadata.version(n) for n in ("mani-skill", "sapien", "torch", "gymnasium")}
        self.details = {"suite": self.task["suite"], "native_task_id": self.task["native_id"],
            "robot": self.robot_id, "controller": plan["control_mode"], "observation_mode": "state_dict+native_rgb_render",
            "task_source_sha256": self.task["source_sha256"], "catalog_version": native.VERSION,
            "sim_backend": kwargs["sim_backend"], "timing_mode": "fixed_control_step",
            "success_definition": "Native info.success accumulated as success_once; success_at_end retained separately",
            "camera_source": "native human-render camera; missing wrist handled by frozen observation binding"}

    def reset(self, seed, episode):
        self.obs, self.info = self.env.reset(seed=seed)
        self.steps = 0
        self.controller = self.env.unwrapped.agent.controller
        controllers = self.controller.controllers
        if "arm" not in controllers or "gripper" not in controllers:
            raise ValueError("Native ManiSkill controller does not expose arm and gripper")
        self.arm, self.gripper = controllers["arm"], controllers["gripper"]
        self.frequency = float(self.env.unwrapped.control_freq)
        self.details["control_frequency_hz"] = self.frequency
        self.episode_metadata = {}
        return self.observation()

    def observation(self):
        import numpy as np
        position, quaternion = pose_xyzw(self.arm.ee_pose_at_base)
        # Panda's controller deliberately commands below the physical lower
        # limit to maintain grasp force. Observation opening uses joint limits.
        limits = array(self.gripper.articulation.get_qlimits())
        if limits.ndim == 3:
            limits = limits[0]
        limits = limits[vector(self.gripper.active_joint_indices).astype(int)]
        low, high = limits[:, 0], limits[:, 1]
        qpos = vector(self.gripper.qpos)
        openness = float(np.clip((qpos - low) / (high - low), 0, 1).mean())
        image = rgb(self.native._render_frame(self.env, self.cuda))
        return {"images": {"front": image}, "image_orientation": "upright", "ee_position": position,
            "ee_quaternion": quaternion, "gripper_open": openness, "instruction": self.task["name"]}

    def step(self, command, source_action):
        import numpy as np
        controllers = self.controller.controllers
        actions = {key: hold_controller(ctrl) for key, ctrl in controllers.items()}
        actions["arm"] = maniskill_arm_command(self.arm, command)
        low, high = controller_bounds(self.gripper)
        grip = low + command["gripper_open"] * (high - low)
        if getattr(self.gripper.config, "use_delta", False):
            raise ValueError("ManiSkill bridge requires absolute gripper position control")
        actions["gripper"] = inverse_linear(grip, low, high) if self.gripper.config.normalize_action else grip
        # CombinedController's order is its public action_mapping, not a guessed
        # arm+gripper suffix (Fetch also contains body and base controllers).
        action = np.concatenate([actions[key] for key in controllers]).astype(np.float32)
        low, high = array(self.env.action_space.low), array(self.env.action_space.high)
        if action.shape != low.shape or not np.isfinite(action).all():
            raise RuntimeError("Native ManiSkill action layout differs from its controllers")
        action = np.clip(action, low, high)
        self.obs, reward, terminated, truncated, self.info = self.env.step(action)
        self.steps += 1
        if "success" not in self.info:
            raise RuntimeError("Native task supplies no success predicate")
        success, failed = bool(scalar(self.info["success"])), bool(scalar(self.info.get("fail", False)))
        # Keep running through transient success, as the native ManiSkill
        # evaluation convention distinguishes once-success from final-success.
        done = failed or (bool(scalar(terminated)) and not success)
        sim_steps = int(self.env.unwrapped.sim_freq / self.frequency)
        return NativeStep(float(scalar(reward)), success, done, bool(scalar(truncated)), action,
            self.steps / self.frequency, self.steps * sim_steps, {"success_at_end": success, "fail": failed})
