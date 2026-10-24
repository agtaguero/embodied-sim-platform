"""Native engines for the shared physical task; no emulation fallback."""
from __future__ import annotations

import numpy as np

from .task import CONTROL_DT, DT, SUBSTEPS, model_xml


class MujocoEngine:
    def __init__(self, settings, initial_q, *, rgb=True, width=160, height=120):
        import mujoco
        self.mj = mujoco
        self.model = mujoco.MjModel.from_xml_string(model_xml(settings))
        self.data = mujoco.MjData(self.model)
        self.data.qpos[:7] = initial_q
        self.data.ctrl[:] = initial_q
        mujoco.mj_forward(self.model, self.data)
        # Only engine stepping advances physics. Renderer is read-only.
        for _ in range(120):
            mujoco.mj_step(self.model, self.data)
        # mj_step integrates qpos/qvel after computing derived poses. Refresh
        # once so state and RGB describe that same post-integration instant.
        mujoco.mj_forward(self.model, self.data)
        self.origin = float(self.data.time)
        self.steps = 0
        self.renderer = mujoco.Renderer(self.model, height=height, width=width) if rgb else None
        self.render_device = None
        if self.renderer is not None:
            from OpenGL import GL
            self.render_device = GL.glGetString(GL.GL_RENDERER).decode("utf-8", errors="replace")

    def state(self):
        d = self.data
        return {"joint_position_rad": d.qpos[:7].copy(),
                "joint_velocity_rad_s": d.qvel[:7].copy(),
                "tcp_position_m": d.site_xpos[self.model.site("tcp").id].copy(),
                "cube_position_m": d.xpos[self.model.body("cube").id].copy(),
                "cube_quaternion_wxyz": d.xquat[self.model.body("cube").id].copy(),
                "cube_velocity_m_s": d.qvel[7:10].copy()}

    def step(self, target):
        self.data.ctrl[:] = target
        for _ in range(SUBSTEPS):
            self.mj.mj_step(self.model, self.data)
        self.mj.mj_forward(self.model, self.data)
        self.steps += SUBSTEPS
        if abs(self.data.time-self.origin-self.steps*DT) > 1e-8:
            raise RuntimeError("MuJoCo clock is not owned by explicit physics steps")

    def image(self):
        if self.renderer is None:
            return None
        before = self.data.time
        self.renderer.update_scene(self.data, camera="overview")
        frame = self.renderer.render().copy()
        if self.data.time != before:
            raise RuntimeError("MuJoCo rendering advanced physics")
        return frame

    def close(self):
        if self.renderer is not None:
            self.renderer.close()

    @property
    def provenance(self):
        return {"engine": "mujoco", "version": self.mj.__version__,
                "physics_owner": "mujoco.mj_step", "physics_steps": self.steps,
                "settle_physics_steps": 120, "time_origin": "first recorded state after native reset and 120 settling steps",
                "physics_dt_seconds": DT, "control_dt_seconds": CONTROL_DT,
                "gravity_compensation": "arm body gravcomp=1; cube gravity enabled",
                "rgb_source": "mujoco.Renderer" if self.renderer else None,
                "render_device": self.render_device,
                "render_physics_steps": 0}
