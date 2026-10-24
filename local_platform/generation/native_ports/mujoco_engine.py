"""MuJoCo dynamics and measured RGB for the full Panda asset task port."""
from __future__ import annotations

import os

import numpy as np

from .task import CONTROL_DT, DT, JOINTS, SUBSTEPS, drive_targets, model_xml


class MujocoEngine:
    def __init__(self, directory, settings, expected_sha256=None, *, rgb=True):
        import mujoco
        self.mj = mujoco
        self.model = mujoco.MjModel.from_xml_string(model_xml(directory, settings, expected_sha256))
        self.data = mujoco.MjData(self.model)
        self.settings = settings
        self.data.qpos[:9] = settings["initial_qpos"]
        self.data.ctrl[:] = settings["initial_qpos"]
        mujoco.mj_forward(self.model, self.data)
        self.steps = 0
        self.tcp = self.model.body("panda_hand_tcp").id
        self.cube = self.model.body("cube").id
        self.renderer = mujoco.Renderer(self.model, height=128, width=128) if rgb else None
        self.render_device = None
        if self.renderer is not None:
            from OpenGL import GL
            value = GL.glGetString(GL.GL_RENDERER)
            if value is None:
                self.renderer.close()
                raise RuntimeError("Native port renderer did not expose its actual device")
            self.render_device = value.decode("utf-8", errors="replace")
            if os.environ.get("LIBGL_ALWAYS_SOFTWARE") == "1" and "llvmpipe" not in self.render_device.lower():
                self.renderer.close()
                raise RuntimeError("Requested software rendering selected another device")
        self.kin_data = mujoco.MjData(self.model)
        self.rotation = self.data.xmat[self.tcp].reshape(3, 3).copy()
        self.jac_position = np.zeros((3, self.model.nv))
        self.jac_rotation = self.jac_position.copy()

    def solve(self, position, qpos):
        qpos = np.asarray(qpos, dtype=float).copy()
        for _ in range(100):
            self.kin_data.qpos[:9] = qpos
            self.mj.mj_forward(self.model, self.kin_data)
            rotation = self.kin_data.xmat[self.tcp].reshape(3, 3)
            rotation_error = sum(np.cross(rotation[:, i], self.rotation[:, i]) for i in range(3)) * .5
            error = np.r_[position - self.kin_data.xpos[self.tcp], rotation_error]
            if np.linalg.norm(error) < 1e-5:
                return qpos
            self.mj.mj_jacBody(self.model, self.kin_data, self.jac_position, self.jac_rotation, self.tcp)
            jac = np.vstack([self.jac_position[:, :7], self.jac_rotation[:, :7]])
            delta = jac.T @ np.linalg.solve(jac @ jac.T + np.eye(6) * 1e-5, error)
            qpos[:7] = np.clip(qpos[:7] + np.clip(delta, -.1, .1), self.model.jnt_range[:7, 0], self.model.jnt_range[:7, 1])
        raise ValueError("Native port Cartesian target is outside bounded IK tolerance")

    def step(self, action):
        targets = drive_targets(action)
        if np.any(targets[:7] < self.model.jnt_range[:7, 0]) or np.any(targets[:7] > self.model.jnt_range[:7, 1]):
            raise ValueError("Native port command is outside source joint limits")
        self.data.ctrl[:] = targets
        for _ in range(SUBSTEPS):
            self.mj.mj_step(self.model, self.data)
        # Integration updates qpos/qvel after derived body poses. Expose one
        # post-step instant to planner feedback, success checks and rendering.
        self.mj.mj_forward(self.model, self.data)
        self.steps += SUBSTEPS
        if abs(self.data.time - self.steps * DT) > 1e-8:
            raise RuntimeError("Native port simulation time advanced outside explicit stepping")
        return targets

    def state(self):
        return {"obs__qpos": self.data.qpos[:9].copy(), "obs__qvel": self.data.qvel[:9].copy(),
                "state__tcp_position_world_m": self.data.xpos[self.tcp].copy(),
                "state__cube_pose_world_wxyz": np.r_[self.data.xpos[self.cube], self.data.xquat[self.cube]],
                "state__cube_velocity": self.data.qvel[9:15].copy(),
                "state__goal_position_world_m": np.asarray(self.settings["goal_position_m"])}

    def frame(self):
        state = self.state()
        if self.renderer is not None:
            before = self.data.time
            self.renderer.update_scene(self.data, camera="base_camera")
            state["obs__rgb_base_camera"] = self.renderer.render().copy()
            if self.data.time != before:
                raise RuntimeError("Native port RGB rendering advanced physics")
        return state

    def close(self):
        if self.renderer is not None:
            self.renderer.close()

    @property
    def provenance(self):
        return {"engine": "mujoco", "engine_version": self.mj.__version__, "physics_owner": "mujoco.mj_step",
                "physics_dt_seconds": DT, "control_dt_seconds": CONTROL_DT, "physics_steps": self.steps,
                "render_physics_steps": 0, "initial_state_set": "once at reset; no state setting during transitions",
                "render_device": self.render_device,
                "robot_asset": "original ManiSkill panda_v2 URDF, collision meshes, inertias and SRDF exclusions",
                "visual_assets": "original robot/table GLB geometry converted offline to OBJ with color/texture",
                "gravity_compensation": "robot gravcomp=1, cube gravity enabled",
                "controller": "native pd_joint_pos units and kp=1000 kd=100 force_limit=100, MuJoCo position actuators",
                "differences": "MuJoCo implicitfast contact solver/friction mixing and renderer differ from SAPIEN; task port, not official benchmark score",
                "joint_order": JOINTS}
