"""All registered native LIBERO suites using the same Panda observation bridge."""
from __future__ import annotations

import hashlib
from pathlib import Path
import random

from .base import (NativeAdapter, NativeStep, array, observation_envelope, mujoco_body_matrix,
                   semantic_command, osc_input_from_physical, execution_info)


class LiberoAdapter(NativeAdapter):
    camera_size = 256
    benchmark_defaults = False
    action_frame = "world"
    reference_point = "gripper0_grip_site_position_robot0_right_hand_orientation"
    def __init__(self, spec, plan, protocol, output_dir):
        super().__init__(spec, plan, protocol, output_dir)
        from local_platform.runners import libero as native
        from local_platform.runners.robocasa import versions
        self.native = native
        identity = native.source_identity(spec.get("source_path"))
        config_file = native._configure_source(Path(output_dir), identity["source_path"])
        import libero.libero as package
        from libero.libero import benchmark
        from libero.libero.envs.env_wrapper import OffScreenRenderEnv
        if (Path(package.__file__).resolve().parent != Path(identity["source_path"]) / "libero/libero"
                or Path(package.config_file).resolve() != config_file):
            raise RuntimeError("Imported LIBERO differs from the frozen source/configuration")
        entry = native.resolve_task(spec["task"])
        suite, index, self.task = native.native_task(benchmark, entry)
        bddl, initial = native.task_files(identity, suite, index, entry)
        self.initial_states = native.reference_states(suite, index, entry)
        indices = protocol["initial_state_indices"]
        if len(indices) != spec["episodes"] or any(i < 0 or i >= len(self.initial_states) for i in indices):
            raise ValueError("LIBERO initial-state indices exceed the native catalog")
        kwargs = dict(bddl_file_name=str(bddl), robots=["Panda"], controller="OSC_POSE",
            initialization_noise=None, control_freq=20,
            horizon=spec["max_steps"] + protocol.get("warmup_steps", 10) + 1,
            use_camera_obs=True, has_offscreen_renderer=True,
            camera_names=["agentview", "robot0_eye_in_hand"], camera_heights=self.camera_size, camera_widths=self.camera_size)
        if self.benchmark_defaults:
            # metric.py supplies only task and camera dimensions; native defaults
            # own initialization, controller, horizon and success termination.
            kwargs = {key: kwargs[key] for key in ("bddl_file_name", "camera_heights", "camera_widths")}
        self.env = OffScreenRenderEnv(**kwargs)
        low, high = self.env.env.action_spec
        if array(low).shape != (7,) or not (array(low) == -1).all() or not (array(high) == 1).all():
            self.close()
            raise RuntimeError("Unexpected native LIBERO action space")
        self.versions = versions("libero", "robosuite", "mujoco", "numpy")
        self.details = {"source": identity, "suite": entry["suite"], "native_task_name": self.task.name,
            "native_task_index": index, "language_instruction": self.task.language,
            "bddl_sha256": native._sha256(bddl), "init_state_file_sha256": native._sha256(initial),
            "robot": "Panda", "controller": "OSC_POSE", "control_frequency_hz": 20,
            "success_definition": "Native LIBERO BDDL check_success after each executed action",
            "timing_mode": "fixed_control_step"}

    def reset(self, seed, episode):
        import numpy as np
        import torch
        index = self.protocol["initial_state_indices"][episode]
        state = np.asarray(self.initial_states[index], dtype="<f8")
        random.seed(seed)
        np.random.seed(seed)
        torch.manual_seed(seed)
        self.env.seed(seed)
        self.env.reset()
        self.obs = self.env.set_init_state(state.copy())
        self.robot = self.env.env.robots[0]
        self.arm = self.robot.controller
        if not self.arm.use_delta or not self.arm.use_ori or self.arm.control_dim != 6:
            raise ValueError("Native LIBERO controller must use six-dimensional delta pose control")
        before = float(self.env.sim.data.time)
        warmup = self.protocol.get("warmup_steps", 10)
        for _ in range(warmup):
            self.obs, _, _, _ = self.env.step(np.asarray([0, 0, 0, 0, 0, 0, -1.], dtype=np.float64))
        self.time_origin = float(self.env.sim.data.time)
        self.steps = 0
        self.episode_metadata = {"init_state_index": index,
            "reference_state_sha256": hashlib.sha256(state.tobytes()).hexdigest(),
            "warmup_control_steps": warmup,
            "warmup_simulation_time_seconds": self.time_origin - before,
            "success_after_warmup": bool(self.env.check_success())}
        return self.observation()

    def observation(self):
        import numpy as np
        obs = self.obs
        qpos = np.asarray(obs["robot0_gripper_qpos"], dtype=np.float32)
        return observation_envelope(images={
            "agentview": {"data": obs["agentview_image"], "role": "front", "orientation": "libero_raw"},
            "robot0_eye_in_hand": {"data": obs["robot0_eye_in_hand_image"], "role": "wrist", "orientation": "libero_raw"}},
            position=obs["robot0_eef_pos"], quaternion=obs["robot0_eef_quat"],
            frame=self.action_frame, reference_point=self.reference_point,
            gripper_open=float(np.clip(abs(qpos).mean() / .04, 0, 1)),
            gripper_joints=qpos, gripper_joint_names=self.robot.gripper.joints,
            world_from_robot_base=mujoco_body_matrix(self.env.sim, self.robot.robot_model.root_body),
            instruction=self.task.language, provenance={"benchmark": "libero", "robot": "Panda", "controlled_arm": "right",
                "position_site": self.robot.gripper.important_sites["grip_site"],
                "orientation_body": self.robot.robot_model.eef_name,
                "base_body": self.robot.robot_model.root_body})

    def step(self, semantic_action):
        import numpy as np
        command = semantic_command(semantic_action, frame=self.action_frame, reference_point=self.reference_point)
        physical = np.r_[command["delta_position"], command["delta_rotation"]]
        arm_action = osc_input_from_physical(self.arm, physical)
        action = np.r_[arm_action, command["gripper_direction"]].astype(np.float32)
        clipped = bool(np.any(physical < self.arm.output_min) or np.any(physical > self.arm.output_max))
        # Pinned robosuite OSC only updates goal_ori for a nonzero rotation.
        # Preserve that native hold rule instead of resetting the orientation goal.
        native_physical = ((arm_action.astype(np.float64) - (self.arm.input_max + self.arm.input_min) / 2)
            * (self.arm.output_max - self.arm.output_min) / (self.arm.input_max - self.arm.input_min)
            + (self.arm.output_max + self.arm.output_min) / 2)
        rotation_hold = bool(np.all(native_physical[3:] == 0))
        self.obs, reward, done, info = self.env.step(action)
        self.steps += 1
        success = bool(self.env.check_success())
        elapsed = float(self.env.sim.data.time) - self.time_origin
        return NativeStep(float(reward), success, bool(done) or success, False, action, elapsed,
            round(elapsed / self.env.env.model_timestep), execution_info(command, clipped=clipped,
                conversion={"arm": "native OSC physical delta inverse scaling", "gripper": "native close/open/hold direction",
                            "zero_rotation_keeps_native_goal": rotation_hold,
                            "rotation_reference": "previous_native_orientation_goal" if rotation_hold else "measured_orientation"},
                **info))

    def frame(self):
        return self.obs["agentview_image"][::-1].copy()
