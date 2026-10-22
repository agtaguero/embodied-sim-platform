"""Isaac Sim 6.2 engine-agnostic physical check, requiring the actual runtime.

API source: https://docs.isaacsim.omniverse.nvidia.com/6.2.0/physics/newton_physics.html
RGB capture: https://docs.isaacsim.omniverse.nvidia.com/6.2.0/replicator_tutorials/tutorial_replicator_getting_started.html
Each invocation chooses one engine before starting the timeline. No fallback.
"""
from __future__ import annotations

import importlib.metadata
import numpy as np


def _camera_scene(stage):
    """Author a lit USD scene; the images come from the native RTX renderer."""
    from pxr import Gf, Sdf, UsdGeom, UsdLux, UsdShade

    for path, color in (("Ground", (.24, .30, .37)), ("Cube", (.95, .26, .055))):
        material = UsdShade.Material.Define(stage, f"/World/Materials/{path}")
        shader = UsdShade.Shader.Define(stage, f"/World/Materials/{path}/Surface")
        shader.CreateIdAttr("UsdPreviewSurface")
        shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(*color))
        shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(.6)
        shader.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(0.0)
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
        UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath(f"/World/{path}")).Bind(material)
    fill = UsdLux.DomeLight.Define(stage, "/World/FillLight")
    fill.CreateIntensityAttr(400.0)
    fill.CreateColorAttr(Gf.Vec3f(.82, .9, 1.0))
    key = UsdLux.DistantLight.Define(stage, "/World/KeyLight")
    key.CreateIntensityAttr(2500.0)
    key.CreateAngleAttr(2.0)
    key.AddRotateXYZOp().Set(Gf.Vec3f(315, 0, 35))
    camera = UsdGeom.Camera.Define(stage, "/World/Camera")
    camera.CreateFocalLengthAttr(32.0)
    camera.CreateHorizontalApertureAttr(24.0)
    camera.CreateClippingRangeAttr(Gf.Vec2f(.01, 100.0))
    eye, target = Gf.Vec3d(3.0, -4.0, 3.0), Gf.Vec3d(0.0, 0.0, 1.0)
    camera.AddTransformOp().Set(Gf.Matrix4d().SetLookAt(eye, target, Gf.Vec3d(0, 0, 1)).GetInverse())
    return str(camera.GetPath())


class _NativeRgb:
    """Replicator captures a fixed physical state, never advances its clock.

    Isaac 6.2's documented ``delta_time=0.0`` capture separates rendering from
    explicit SimulationManager stepping. We also verify the native counters so
    any future runtime change that advances physics fails instead of silently
    producing a differently timed experiment.
    """

    def __init__(self, stage, media, manager):
        import omni.replicator.core as rep
        self.rep, self.media, self.manager = rep, media, manager
        rep.orchestrator.set_capture_on_play(False)
        self.product = rep.create.render_product(_camera_scene(stage), (media.width, media.height))
        self.annotator = rep.AnnotatorRegistry.get_annotator("rgb", device="cpu")
        self.annotator.attach(self.product)
        self.calls = 0
        self.subframes = 0

    def capture(self, step, simulation_time, body):
        if not self.media.should_capture(simulation_time):
            return
        before_steps = self.manager.get_num_physics_steps()
        before_time = self.manager.get_simulation_time()
        before_pose = tuple(value.numpy().copy() for value in body.get_world_poses())
        subframes = 4 if self.calls == 0 else 2
        self.rep.orchestrator.step(rt_subframes=subframes, delta_time=0.0, pause_timeline=False)
        if (self.manager.get_num_physics_steps() != before_steps
                or abs(self.manager.get_simulation_time() - before_time) > 1e-9):
            raise RuntimeError("Native RGB capture unexpectedly advanced physics")
        if any(not np.array_equal(previous, current.numpy())
               for previous, current in zip(before_pose, body.get_world_poses())):
            raise RuntimeError("Native RGB capture unexpectedly changed the physical pose")
        frame = np.asarray(self.annotator.get_data())
        if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] not in (3, 4) or frame.size == 0:
            raise RuntimeError(f"RTX renderer returned invalid RGB data: {frame.shape}, {frame.dtype}")
        self.media.capture(frame[:, :, :3], step=step, simulation_time=simulation_time)
        self.calls += 1
        self.subframes += subframes

    def close(self):
        self.annotator.detach(self.product)
        self.product.destroy()


def run(spec, emit, record, register_shutdown, *, media=None):
    installed = importlib.metadata.version("isaacsim")
    if not installed.startswith("6.2."):
        raise RuntimeError(f"Isaac Sim 6.2 is required; installed runtime is {installed}")
    if spec["task"] != "cube-drop" or spec["policy"] != "passive":
        raise ValueError("Isaac Physics Lab only supports passive cube-drop")
    # Omniverse/pxr modules must only be imported after SimulationApp exists.
    from isaacsim.simulation_app import SimulationApp
    # Persist worker results before Kit performs its native process shutdown.
    capture_enabled = media is not None and media.enabled
    launch = {"headless": True, "fast_shutdown": True, "enable_crashreporter": False,
              "renderer": "RaytracedLighting" if capture_enabled else "MinimalRendering",
              "disable_viewport_updates": not capture_enabled}
    if capture_enabled:
        launch.update(width=media.width, height=media.height, active_gpu=0, multi_gpu=False)
    else:
        launch["minimal_shading_mode"] = 4
    app = SimulationApp(launch)
    register_shutdown(app.close)
    episodes, trajectory = [], []
    import omni.timeline
    import omni.usd
    from isaacsim.core.utils.extensions import enable_extension
    if spec["backend"] == "newton":
        enable_extension("isaacsim.physics.newton")
        enable_extension("isaacsim.physics.newton.tensors")
    enable_extension("isaacsim.core.experimental.prims")
    from isaacsim.core.experimental.prims import RigidPrim
    from isaacsim.core.simulation_manager import SimulationManager
    from pxr import Gf, UsdGeom, UsdPhysics, PhysxSchema
    timeline = omni.timeline.get_timeline_interface()
    total_render_calls = total_subframes = 0
    for episode in range(spec["episodes"]):
        timeline.stop()
        omni.usd.get_context().new_stage()
        # Deliver stage lifecycle events before registering new body callbacks.
        app.update()
        stage = omni.usd.get_context().get_stage()
        UsdGeom.SetStageMetersPerUnit(stage, 1.0)
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
        if SimulationManager.get_active_physics_engine() != spec["backend"]:
            if not SimulationManager.switch_physics_engine(spec["backend"]):
                raise RuntimeError(f"Could not activate {spec['backend']}")
        if SimulationManager.get_active_physics_engine() != spec["backend"]:
            raise RuntimeError("Active physics engine does not match requested backend")
        if capture_enabled:
            SimulationManager.enable_fabric(True)
        if spec["backend"] == "newton":
            from isaacsim.core.simulation_manager.impl.mjc_scene import NewtonMjcScene
            scene = NewtonMjcScene("/World/PhysicsScene")
            scene.set_dt(1 / 60)
            scene.set_gravity((0.0, 0.0, -9.81))
        else:
            scene = UsdPhysics.Scene.Define(stage, "/World/PhysicsScene")
            scene.CreateGravityDirectionAttr(Gf.Vec3f(0, 0, -1))
            scene.CreateGravityMagnitudeAttr(9.81)
            PhysxSchema.PhysxSceneAPI.Apply(scene.GetPrim()).CreateTimeStepsPerSecondAttr(60)
        ground = UsdGeom.Cube.Define(stage, "/World/Ground")
        ground.CreateSizeAttr(1.0)
        ground.AddTranslateOp().Set(Gf.Vec3f(0, 0, -.1))
        ground.AddScaleOp().Set(Gf.Vec3f(10, 10, .2))
        UsdPhysics.CollisionAPI.Apply(ground.GetPrim())
        cube = UsdGeom.Cube.Define(stage, "/World/Cube")
        cube.CreateSizeAttr(.5)
        cube.AddTranslateOp().Set(Gf.Vec3d(0, 0, 2))
        UsdPhysics.CollisionAPI.Apply(cube.GetPrim())
        UsdPhysics.RigidBodyAPI.Apply(cube.GetPrim())
        mass = UsdPhysics.MassAPI.Apply(cube.GetPrim())
        mass.CreateMassAttr(1.0)
        mass.CreateDiagonalInertiaAttr(Gf.Vec3f(1 / 24, 1 / 24, 1 / 24))
        rgb = _NativeRgb(stage, media, SimulationManager) if capture_enabled else None
        body = RigidPrim("/World/Cube")
        app.update()
        timeline.play()
        app.update()
        if not body.is_physics_tensor_entity_valid():
            raise RuntimeError("Physics body tensor view did not initialize")
        initial, _ = body.get_world_poses()
        warmup_steps = SimulationManager.get_num_physics_steps()
        initial_simulation_time = SimulationManager.get_simulation_time()
        simulation_device = str(SimulationManager.get_device())
        if rgb is not None:
            # Keep engine render callbacks active. Replicator holds timeline
            # time fixed during capture; only our explicit steps advance physics.
            media.start_episode(episode + 1)
            rgb.capture(0, 0.0, body)
        record(trajectory, episode, 0, initial.numpy()[0])
        emit("log", level="info", message=f"Isaac Sim {installed}, active backend={SimulationManager.get_active_physics_engine()}; running real cube contact test")
        previous_z = float(initial.numpy()[0, 2])
        speed = 0.0
        for step in range(1, spec["max_steps"] + 1):
            SimulationManager.step(steps=1, update_fabric=capture_enabled)
            positions, _ = body.get_world_poses()
            pos = positions.numpy()[0]
            if not np.all(np.isfinite(pos)):
                raise RuntimeError("Non-finite Isaac physics state")
            speed = (float(pos[2]) - previous_z) * 60
            previous_z = float(pos[2])
            record(trajectory, episode, step, pos)
            if rgb is not None:
                rgb.capture(step, SimulationManager.get_simulation_time() - initial_simulation_time, body)
            if step % max(1, spec["max_steps"] // 20) == 0:
                emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step, max_steps=spec["max_steps"], progress=(episode + step / spec["max_steps"]) / spec["episodes"])
        item = {"episode": episode + 1, "seed": spec["seed"] + episode, "reward": 0.0, "steps": spec["max_steps"], "success": bool(abs(previous_z - .25) < .04 and abs(speed) < .1), "terminated": False, "truncated": True, "final_height_m": previous_z,
                "warmup_steps_observed": warmup_steps, "warmup_simulation_time_seconds": initial_simulation_time,
                "physics_steps_observed": SimulationManager.get_num_physics_steps() - warmup_steps,
                "simulation_duration_seconds": SimulationManager.get_simulation_time() - initial_simulation_time,
                "render_capture_calls": rgb.calls if rgb else 0,
                "render_subframes_requested": rgb.subframes if rgb else 0,
                "first_observed_height_m": float(initial.numpy()[0, 2])}
        if item["physics_steps_observed"] != spec["max_steps"]:
            raise RuntimeError("Observed physics step count does not match the requested episode length")
        if rgb is not None:
            media.end_episode()
            total_render_calls += rgb.calls
            total_subframes += rgb.subframes
            rgb.close()
        episodes.append(item)
        emit("episode", **item)
        timeline.stop()
    return episodes, trajectory, {"isaacsim": installed}, {"active_physics_engine": spec["backend"], "time_step_seconds": 1 / 60,
        "simulation_device": simulation_device,
        "rendering": {"capture_mode": media.mode if media else "none", "renderer": launch["renderer"],
            "camera_prim": "/World/Camera" if capture_enabled else None,
            "render_device": "GPU 0 (RTX/Vulkan)" if capture_enabled else None,
            "native_rgb_source": "omni.replicator.core rgb annotator" if capture_enabled else None,
            "resolution": [media.width, media.height] if capture_enabled else None,
            "render_capture_calls": total_render_calls, "render_subframes_requested": total_subframes,
            "physics_steps_during_capture": 0, "capture_delta_time_seconds": 0.0,
            "time_origin": "First observed state after native physics initialization; warmup recorded per episode."},
        "configured_initial_height_m": 2.0, "cube_size_m": .5, "mass_kg": 1.0,
        "success_definition": "Physics check: final cube center within 0.04 m of 0.25 m, vertical speed below 0.1 m/s.",
        "solver_settings": "Engine defaults; physical parameters shared, bitwise trajectory equality not asserted."}
