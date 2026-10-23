"""All registered native LIBERO suites using the same Panda observation bridge."""
from __future__ import annotations

import hashlib
from pathlib import Path
import random

from .base import NativeAdapter, NativeStep, array


class LiberoAdapter(NativeAdapter):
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
        self.env = OffScreenRenderEnv(bddl_file_name=str(bddl), robots=["Panda"], controller="OSC_POSE",
            initialization_noise=None, control_freq=20,
            horizon=spec["max_steps"] + protocol.get("warmup_steps", 10) + 1,
            use_camera_obs=True, has_offscreen_renderer=True,
            camera_names=["agentview", "robot0_eye_in_hand"], camera_heights=256, camera_widths=256)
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
        return {"images": {"front": obs["agentview_image"], "wrist": obs["robot0_eye_in_hand_image"]},
            "image_orientation": "libero_raw", "ee_position": np.asarray(obs["robot0_eef_pos"], dtype=np.float32),
            "ee_quaternion": np.asarray(obs["robot0_eef_quat"], dtype=np.float32),
            "gripper_qpos": qpos, "gripper_open": float(np.clip(abs(qpos).mean() / .04, 0, 1)),
            "instruction": self.task.language}

    def step(self, command, source_action):
        import numpy as np
        action = np.asarray(source_action, dtype=np.float32)
        self.obs, reward, done, info = self.env.step(action)
        self.steps += 1
        success = bool(self.env.check_success())
        elapsed = float(self.env.sim.data.time) - self.time_origin
        return NativeStep(float(reward), success, bool(done) or success, False, action, elapsed,
            round(elapsed / self.env.env.model_timestep), info)

    def frame(self):
        return self.obs["agentview_image"][::-1].copy()
