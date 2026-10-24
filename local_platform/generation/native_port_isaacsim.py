"""PhysX/RTX binding of the original-asset ManiSkill Panda/PushCube task port."""
from __future__ import annotations

import numpy as np

from .native_ports import generate_with_engine
from .native_ports.mujoco_engine import MujocoEngine as Kinematics
from .native_ports.task import CAMERA_EYE, CAMERA_TARGET, DT, JOINTS, SUBSTEPS, drive_targets
from .portable.isaac import IsaacSession, IsaacEngine as RenderLifecycle


class IsaacEngine(RenderLifecycle):
    def __init__(self, directory, settings, expected_sha256=None, *, session, rgb=True):
        import omni.timeline
        import omni.usd
        from isaacsim.core.experimental.prims import Articulation, RigidPrim
        from .native_port_isaac_assets import author
        self.settings, self.session, self.manager = settings, session, session.manager
        self.timeline = omni.timeline.get_timeline_interface()
        self.timeline.stop()
        omni.usd.get_context().new_stage()
        session.app.update()
        self.stage = omni.usd.get_context().get_stage()
        if self.manager.get_active_physics_engine() != "physx":
            if not self.manager.switch_physics_engine("physx"):
                raise RuntimeError("Unable to activate native port PhysX backend")
        if self.manager.get_active_physics_engine() != "physx":
            raise RuntimeError("Native port did not select PhysX")
        self.manager.enable_fabric(rgb)
        # Parser/FK/Jacobian only: Kinematics.step is never called in this binding.
        self.kin = Kinematics(directory, settings, expected_sha256, rgb=False)
        paths = author(self.stage, self.kin, directory, expected_sha256)
        self.arm, self.cube = Articulation("/World/Robot"), RigidPrim("/World/Cube")
        self.links = RigidPrim([path for body_id, path in paths.items()
                                if self.kin.model.body(body_id).name != "cube"], resolve_paths=False)
        self.link_ids = [self.kin.model.body(path.rsplit("/", 1)[-1]).id for path in self.links.paths]
        self.hand_index = self.link_ids.index(self.kin.model.body("panda_hand").id)
        self.max_link_position_error = 0.
        session.app.update()
        self.timeline.play()
        session.app.update()
        self.indices = [self.arm.dof_names.index(name) for name in JOINTS]
        initial = np.asarray(settings["initial_qpos"])[None, :]
        self.arm.set_dof_positions(initial, dof_indices=self.indices)
        self.arm.set_dof_velocities(np.zeros((1, 9)), dof_indices=self.indices)
        self.arm.set_dof_armatures([0.], dof_indices=self.indices)
        self.arm.set_dof_position_targets(initial, dof_indices=self.indices)
        stiffness, damping = self.arm.get_dof_gains(dof_indices=self.indices)
        if not (np.allclose(stiffness.numpy(), 1000., rtol=1e-5)
                and np.allclose(damping.numpy(), 100., rtol=1e-5)):
            raise RuntimeError("Native port PhysX PD gains differ from source rad/metre units")
        self.measured_gains = {"kp": stiffness.numpy().tolist(), "kd": damping.numpy().tolist()}
        self.cube.set_world_poses(np.asarray(settings["cube_position_m"])[None, :], np.asarray([[1., 0., 0., 0.]]))
        self.cube.set_velocities(np.zeros((1, 3)), np.zeros((1, 3)))
        self.manager.step(steps=5, update_fabric=rgb)
        self.origin = self.manager.get_simulation_time()
        self.origin_steps = self.manager.get_num_physics_steps()
        self.steps = 0
        self.product = self.annotator = None
        if rgb:
            self._camera()

    def _camera(self):
        import omni.replicator.core as rep
        from pxr import Gf, UsdGeom, UsdLux
        light = UsdLux.DomeLight.Define(self.stage, "/World/Light")
        light.CreateIntensityAttr(300.)
        camera = UsdGeom.Camera.Define(self.stage, "/World/Camera")
        camera.CreateFocalLengthAttr(9.)
        camera.CreateHorizontalApertureAttr(18.)
        camera.CreateVerticalApertureAttr(18.)
        camera.CreateClippingRangeAttr(Gf.Vec2f(.01, 100.))
        matrix = Gf.Matrix4d().SetLookAt(Gf.Vec3d(*CAMERA_EYE), Gf.Vec3d(*CAMERA_TARGET), Gf.Vec3d(0,0,1)).GetInverse()
        camera.AddTransformOp().Set(matrix)
        self.rep = rep
        rep.orchestrator.set_capture_on_play(False)
        self.product = rep.create.render_product("/World/Camera", (128, 128))
        self.annotator = rep.AnnotatorRegistry.get_annotator("rgb", device="cpu")
        self.annotator.attach(self.product)
        self.captures = 0

    def state(self):
        qpos = self.arm.get_dof_positions().numpy()[0, self.indices].copy()
        qvel = self.arm.get_dof_velocities().numpy()[0, self.indices].copy()
        position, quaternion = self.cube.get_world_poses()
        linear, angular = self.cube.get_velocities()
        self.kin.data.qpos[:9] = qpos
        self.kin.mj.mj_forward(self.kin.model, self.kin.data)
        link_positions, link_quaternions = self.links.get_world_poses()
        link_positions, link_quaternions = link_positions.numpy(), link_quaternions.numpy()
        error = float(np.max(np.linalg.norm(link_positions - self.kin.data.xpos[self.link_ids], axis=1)))
        self.max_link_position_error = max(self.max_link_position_error, error)
        if error > .0005:
            raise RuntimeError(f"PhysX measured robot geometry differs from original joint frames: {error} m")
        hand_rotation = np.empty(9)
        self.kin.mj.mju_quat2Mat(hand_rotation, link_quaternions[self.hand_index].astype(float))
        tcp = link_positions[self.hand_index] + hand_rotation.reshape(3, 3) @ self.kin.model.body_pos[self.kin.tcp]
        return {"obs__qpos": qpos, "obs__qvel": qvel,
                "state__tcp_position_world_m": tcp,
                "state__cube_pose_world_wxyz": np.r_[position.numpy()[0], quaternion.numpy()[0]],
                "state__cube_velocity": np.r_[linear.numpy()[0], angular.numpy()[0]],
                "state__goal_position_world_m": np.asarray(self.settings["goal_position_m"])}

    def solve(self, position, qpos):
        return self.kin.solve(position, qpos)

    def step(self, action):
        targets = drive_targets(action)
        if np.any(targets[:7] < self.kin.model.jnt_range[:7, 0]) or np.any(targets[:7] > self.kin.model.jnt_range[:7, 1]):
            raise ValueError("Native port command is outside source joint limits")
        self.arm.set_dof_position_targets(targets[None, :], dof_indices=self.indices)
        self.manager.step(steps=SUBSTEPS, update_fabric=self.session.rgb)
        self.steps += SUBSTEPS
        if self.manager.get_num_physics_steps() - self.origin_steps != self.steps:
            raise RuntimeError("Native port PhysX advanced outside explicit stepping")
        if abs(self.manager.get_simulation_time() - self.origin - self.steps*DT) > 1e-5:
            raise RuntimeError("Native port PhysX timestep differs")
        return targets

    def frame(self):
        state = self.state()
        image = self.image()
        if image is not None:
            state["obs__rgb_base_camera"] = image
        return state

    @property
    def provenance(self):
        return {"engine": "isaacsim", "engine_version": "6.2.0.0", "physics_owner": "SimulationManager.step/PhysX",
                "active_physics_engine": self.manager.get_active_physics_engine(), "physics_dt_seconds": DT,
                "physics_steps": self.steps, "render_physics_steps": 0, "initial_settle_physics_steps": 5,
                "initialization_physics_steps_observed": self.origin_steps,
                "measured_physx_pd_gains": self.measured_gains,
                "max_measured_link_vs_original_fk_position_error_m": self.max_link_position_error,
                "kinematics": "MuJoCo URDF parser/FK/Jacobian only; no MuJoCo dynamics",
                "state_overwrites_after_reset": 0, "camera": "RTX Replicator 128x128 original camera pose/FOV",
                "robot_asset": "original Panda meshes/inertias/joint frames/SRDF exclusions; massless frames are not invented rigid bodies",
                "controller": "PhysX force PD, kp1000/kd100/force100; source rad/metre units and normalized mimic mapping",
                "differences": "Isaac PhysX articulation/contacts and RTX renderer differ from SAPIEN; port-local planner, no official score"}


def generate(spec, output_dir, emit):
    if spec["recipe"]["backend_id"] != "isaacsim":
        raise ValueError("Isaac task provider requires the Isaac Sim binding")
    session = None
    def factory(directory, settings, expected_sha256, *, rgb):
        nonlocal session
        if session is None:
            session = IsaacSession(rgb=rgb, width=128, height=128)
        return IsaacEngine(directory, settings, expected_sha256, session=session, rgb=rgb)
    try:
        return generate_with_engine(spec, output_dir, emit, factory)
    finally:
        if session is not None:
            import atexit
            atexit.register(session.close)
