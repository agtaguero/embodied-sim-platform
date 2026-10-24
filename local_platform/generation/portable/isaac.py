"""Isaac Sim 6.2 / PhysX implementation of the shared primitive Panda task.

MuJoCo parses the common model and supplies kinematic calculations only. All
recorded state and contacts come from PhysX. No mj_step is called in this path.
"""
from __future__ import annotations

import importlib.metadata
import numpy as np

from .task import CAMERA_EYE, CAMERA_TARGET, CONTROL_DT, DT, FORCE_LIMIT, KD, KP, SUBSTEPS, Kinematics


class IsaacSession:
    def __init__(self, *, rgb=True, width=160, height=120):
        if importlib.metadata.version("isaacsim") != "6.2.0.0":
            raise RuntimeError("Portable Isaac provider requires the pinned Isaac Sim 6.2.0.0 runtime")
        from isaacsim.simulation_app import SimulationApp
        self.app = SimulationApp({"headless": True, "fast_shutdown": True,
            "enable_crashreporter": False, "renderer": "RaytracedLighting" if rgb else "MinimalRendering",
            "disable_viewport_updates": not rgb, "width": width, "height": height,
            "active_gpu": 0, "multi_gpu": False, "anti_aliasing": 0})
        from isaacsim.core.utils.extensions import enable_extension
        enable_extension("isaacsim.core.experimental.prims")
        from isaacsim.core.simulation_manager import SimulationManager
        self.manager = SimulationManager
        self.rgb, self.width, self.height = rgb, width, height
        self.closed = False

    def close(self):
        if not self.closed:
            self.closed = True
            self.app.close()


class IsaacEngine:
    def __init__(self, settings, initial_q, *, session):
        import omni.timeline
        import omni.usd
        from isaacsim.core.experimental.prims import Articulation, RigidPrim
        self.session = session
        self.manager = session.manager
        self.timeline = omni.timeline.get_timeline_interface()
        self.timeline.stop()
        omni.usd.get_context().new_stage()
        session.app.update()
        self.stage = omni.usd.get_context().get_stage()
        if self.manager.get_active_physics_engine() != "physx":
            if not self.manager.switch_physics_engine("physx"):
                raise RuntimeError("Unable to activate requested PhysX backend")
        if self.manager.get_active_physics_engine() != "physx":
            raise RuntimeError("Wrong Isaac physics engine")
        self.manager.enable_fabric(session.rgb)
        self.kin = Kinematics(settings)
        self._author(settings)
        self.arm = Articulation("/World/Robot")
        self.cube = RigidPrim("/World/Cube")
        session.app.update()
        self.timeline.play()
        session.app.update()
        self.indices = [self.arm.dof_names.index(f"joint{i+1}") for i in range(7)]
        self.arm.set_dof_positions(np.asarray(initial_q)[None, :], dof_indices=self.indices)
        self.arm.set_dof_velocities(np.zeros((1, 7)), dof_indices=self.indices)
        self.arm.set_dof_armatures([.05], dof_indices=self.indices)
        self.arm.set_dof_position_targets(np.asarray(initial_q)[None, :], dof_indices=self.indices)
        stiffness, damping = self.arm.get_dof_gains(dof_indices=self.indices)
        if not (np.allclose(stiffness.numpy(), KP, rtol=1e-5)
                and np.allclose(damping.numpy(), KD + .1, rtol=1e-5)):
            raise RuntimeError("Portable PhysX PD gains differ from the shared radian contract")
        self.measured_gains = {"kp": stiffness.numpy().tolist(), "kd": damping.numpy().tolist()}
        self.manager.step(steps=120, update_fabric=session.rgb)
        self.origin = self.manager.get_simulation_time()
        self.origin_steps = self.manager.get_num_physics_steps()
        self.steps = 0
        self.product = self.annotator = None
        if session.rgb:
            self._camera()

    def _author(self, settings):
        from pxr import Gf, UsdGeom, UsdPhysics, PhysxSchema, UsdShade
        stage = self.stage
        UsdGeom.SetStageMetersPerUnit(stage, 1.)
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
        UsdGeom.Xform.Define(stage, "/World")
        scene = UsdPhysics.Scene.Define(stage, "/World/PhysicsScene")
        scene.CreateGravityDirectionAttr(Gf.Vec3f(0, 0, -1))
        scene.CreateGravityMagnitudeAttr(9.81)
        phys = PhysxSchema.PhysxSceneAPI.Apply(scene.GetPrim())
        phys.CreateTimeStepsPerSecondAttr(round(1/DT))
        material = UsdShade.Material.Define(stage, "/World/ContactMaterial")
        mat = UsdPhysics.MaterialAPI.Apply(material.GetPrim())
        mat.CreateStaticFrictionAttr(settings["friction"])
        mat.CreateDynamicFrictionAttr(settings["friction"])
        mat.CreateRestitutionAttr(0.)

        def quaternion(q):
            return Gf.Quatf(float(q[0]), Gf.Vec3f(*map(float, q[1:])))

        def collision(prim):
            UsdPhysics.CollisionAPI.Apply(prim)
            api = PhysxSchema.PhysxCollisionAPI.Apply(prim)
            api.CreateContactOffsetAttr(.001)
            api.CreateRestOffsetAttr(0.)
            UsdShade.MaterialBindingAPI.Apply(prim).Bind(material, materialPurpose="physics")

        floor = UsdGeom.Cube.Define(stage, "/World/Floor")
        floor.CreateSizeAttr(1.)
        floor.AddTranslateOp().Set(Gf.Vec3f(.4, 0, -.05))
        floor.AddScaleOp().Set(Gf.Vec3f(3, 3, .1))
        floor.CreateDisplayColorAttr([Gf.Vec3f(.25, .3, .34)])
        collision(floor.GetPrim())
        robot = UsdGeom.Xform.Define(stage, "/World/Robot")
        UsdPhysics.ArticulationRootAPI.Apply(robot.GetPrim())
        articulation = PhysxSchema.PhysxArticulationAPI.Apply(robot.GetPrim())
        articulation.CreateEnabledSelfCollisionsAttr(False)
        articulation.CreateSolverPositionIterationCountAttr(32)
        articulation.CreateSolverVelocityIterationCountAttr(4)
        model, data = self.kin.model, self.kin.data
        data.qpos[:7] = 0
        self.kin.mj.mj_forward(model, data)
        paths = {}
        for body_id in range(1, model.nbody):
            name = model.body(body_id).name
            path = "/World/Cube" if name == "cube" else f"/World/Robot/{name}"
            paths[body_id] = path
            body = UsdGeom.Xform.Define(stage, path)
            body.AddTranslateOp().Set(Gf.Vec3d(*map(float, data.xpos[body_id])))
            body.AddOrientOp().Set(quaternion(data.xquat[body_id]))
            UsdPhysics.RigidBodyAPI.Apply(body.GetPrim())
            rigid = PhysxSchema.PhysxRigidBodyAPI.Apply(body.GetPrim())
            rigid.CreateDisableGravityAttr(name != "cube")
            mass = UsdPhysics.MassAPI.Apply(body.GetPrim())
            mass.CreateMassAttr(float(model.body_mass[body_id]) or 1.)
            mass.CreateCenterOfMassAttr(Gf.Vec3f(*map(float, model.body_ipos[body_id])))
            inertia = np.maximum(model.body_inertia[body_id], 1e-5)
            mass.CreateDiagonalInertiaAttr(Gf.Vec3f(*map(float, inertia)))
            mass.CreatePrincipalAxesAttr(quaternion(model.body_iquat[body_id]))
            for geom_id in range(model.body_geomadr[body_id], model.body_geomadr[body_id]+model.body_geomnum[body_id]):
                size = model.geom_size[geom_id]
                kind = int(model.geom_type[geom_id])
                geom_path = f"{path}/{model.geom(geom_id).name or 'shape'}"
                if kind == 6:  # MuJoCo box
                    geom = UsdGeom.Cube.Define(stage, geom_path)
                    geom.CreateSizeAttr(1.)
                    geom.AddScaleOp().Set(Gf.Vec3f(*map(float, 2*size)))
                elif kind in (3, 5):
                    geom = (UsdGeom.Capsule if kind == 3 else UsdGeom.Cylinder).Define(stage, geom_path)
                    geom.CreateRadiusAttr(float(size[0]))
                    geom.CreateHeightAttr(float(size[1]*2))
                    geom.CreateAxisAttr("Z")
                elif kind == 2:
                    geom = UsdGeom.Sphere.Define(stage, geom_path)
                    geom.CreateRadiusAttr(float(size[0]))
                else:
                    raise ValueError(f"Unexpected shared geometry type {kind}")
                # xform order must be translate, orient, scale (not scaled translation).
                scale_ops = geom.GetOrderedXformOps()
                translate = geom.AddTranslateOp(); translate.Set(Gf.Vec3f(*map(float, model.geom_pos[geom_id])))
                orient = geom.AddOrientOp(); orient.Set(quaternion(model.geom_quat[geom_id]))
                geom.SetXformOpOrder([translate, orient, *scale_ops])
                geom.CreateDisplayColorAttr([Gf.Vec3f(*map(float, model.geom_rgba[geom_id, :3]))])
                collision(geom.GetPrim())
        for body_id, path in paths.items():
            name = model.body(body_id).name
            if name == "cube":
                continue
            parent_id = model.body_parentid[body_id]
            joint_number = int(name[4:]) if name.startswith("link") else None
            joint_name = f"joint{joint_number}" if joint_number else f"fixed_{name}"
            cls = UsdPhysics.RevoluteJoint if joint_number else UsdPhysics.FixedJoint
            joint = cls.Define(stage, f"/World/Robot/{joint_name}")
            if parent_id:
                joint.CreateBody0Rel().SetTargets([paths[parent_id]])
            joint.CreateBody1Rel().SetTargets([path])
            joint.CreateLocalPos0Attr(Gf.Vec3f(*map(float, model.body_pos[body_id])))
            joint.CreateLocalRot0Attr(quaternion(model.body_quat[body_id]))
            joint.CreateLocalPos1Attr(Gf.Vec3f(0, 0, 0))
            joint.CreateLocalRot1Attr(Gf.Quatf(1.))
            joint.CreateCollisionEnabledAttr(False)
            if joint_number:
                i = joint_number-1
                joint.CreateAxisAttr("Z")
                joint.CreateLowerLimitAttr(float(np.rad2deg(model.jnt_range[i, 0])))
                joint.CreateUpperLimitAttr(float(np.rad2deg(model.jnt_range[i, 1])))
                drive = UsdPhysics.DriveAPI.Apply(joint.GetPrim(), "angular")
                drive.CreateTypeAttr("force")
                # USD angular drives use force/degree; PhysX tensors use force/rad.
                drive.CreateStiffnessAttr(float(np.deg2rad(KP[i])))
                drive.CreateDampingAttr(float(np.deg2rad(KD[i] + .1)))  # actuator kv + passive damping
                drive.CreateMaxForceAttr(float(FORCE_LIMIT[i]))
        goal = UsdGeom.Cylinder.Define(stage, "/World/Goal")
        goal.CreateRadiusAttr(.035); goal.CreateHeightAttr(.002)
        goal.AddTranslateOp().Set(Gf.Vec3f(*settings["goal_position_m"][:2], .001))
        goal.CreateDisplayColorAttr([Gf.Vec3f(.1, .8, .25)])

    def _camera(self):
        import omni.replicator.core as rep
        from pxr import Gf, UsdGeom, UsdLux
        light = UsdLux.DomeLight.Define(self.stage, "/World/Light")
        light.CreateIntensityAttr(300.)
        camera = UsdGeom.Camera.Define(self.stage, "/World/Camera")
        # Match 50 degree vertical FOV at the shared 4:3 resolution.
        camera.CreateFocalLengthAttr(float(9 / np.tan(np.deg2rad(25))))
        camera.CreateHorizontalApertureAttr(24.)
        camera.CreateVerticalApertureAttr(18.)
        camera.CreateClippingRangeAttr(Gf.Vec2f(.01, 50.))
        matrix = Gf.Matrix4d().SetLookAt(Gf.Vec3d(*CAMERA_EYE), Gf.Vec3d(*CAMERA_TARGET), Gf.Vec3d(0, 0, 1)).GetInverse()
        camera.AddTransformOp().Set(matrix)
        self.rep = rep
        rep.orchestrator.set_capture_on_play(False)
        self.product = rep.create.render_product("/World/Camera", (self.session.width, self.session.height))
        self.annotator = rep.AnnotatorRegistry.get_annotator("rgb", device="cpu")
        self.annotator.attach(self.product)
        self.captures = 0

    def state(self):
        q = self.arm.get_dof_positions().numpy()[0, self.indices].copy()
        dq = self.arm.get_dof_velocities().numpy()[0, self.indices].copy()
        position, quaternion = self.cube.get_world_poses()
        return {"joint_position_rad": q, "joint_velocity_rad_s": dq,
                "tcp_position_m": self.kin.forward(q),
                "cube_position_m": position.numpy()[0].copy(),
                "cube_quaternion_wxyz": quaternion.numpy()[0].copy(),
                "cube_velocity_m_s": self.cube.get_velocities()[0].numpy()[0].copy()}

    def step(self, target):
        self.arm.set_dof_position_targets(np.asarray(target)[None, :], dof_indices=self.indices)
        self.manager.step(steps=SUBSTEPS, update_fabric=self.session.rgb)
        self.steps += SUBSTEPS
        if self.manager.get_num_physics_steps()-self.origin_steps != self.steps:
            raise RuntimeError("Isaac physics step counter changed outside explicit stepping")
        if abs(self.manager.get_simulation_time()-self.origin-self.steps*DT) > 1e-5:
            raise RuntimeError("Isaac physics time differs from requested steps")

    def image(self):
        if self.annotator is None:
            return None
        before_steps = self.manager.get_num_physics_steps()
        before_time = self.manager.get_simulation_time()
        before_state = self.state()
        self.rep.orchestrator.step(rt_subframes=4 if not self.captures else 1, delta_time=0.0, pause_timeline=False)
        if self.manager.get_num_physics_steps() != before_steps or self.manager.get_simulation_time() != before_time:
            raise RuntimeError("Isaac RGB capture advanced physics")
        if any(not np.array_equal(before_state[k], self.state()[k]) for k in before_state):
            raise RuntimeError("Isaac RGB capture changed physical state")
        result = np.asarray(self.annotator.get_data())
        if result.dtype != np.uint8 or result.shape != (self.session.height, self.session.width, 4):
            raise RuntimeError(f"Invalid Isaac RTX image: {result.shape}/{result.dtype}")
        self.captures += 1
        return result[:, :, :3].copy()

    def close(self):
        if self.annotator is not None:
            self.annotator.detach(self.product)
            self.product.destroy()
        self.timeline.stop()

    @property
    def provenance(self):
        return {"engine": "isaacsim", "version": importlib.metadata.version("isaacsim"),
                "active_physics_engine": self.manager.get_active_physics_engine(),
                "physics_owner": "SimulationManager.step/PhysX", "physics_steps": self.steps,
                "settle_physics_steps": 120, "initialization_physics_steps_observed": self.origin_steps,
                "measured_physx_pd_gains": self.measured_gains,
                "time_origin": "first recorded state after native initialization and 120 explicit settling steps",
                "physics_dt_seconds": DT, "control_dt_seconds": CONTROL_DT,
                "gravity_compensation": "arm rigid bodies disableGravity=true; cube gravity enabled",
                "kinematics": "shared MJCF forward/Jacobian only; no MuJoCo dynamics stepping",
                "rgb_source": "RTX Replicator rgb annotator" if self.annotator else None,
                "render_physics_steps": 0}
