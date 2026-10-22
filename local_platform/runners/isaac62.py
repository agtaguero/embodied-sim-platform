"""Isaac Sim 6.2 engine-agnostic physical check, requiring the actual runtime.

API source: https://docs.isaacsim.omniverse.nvidia.com/6.2.0/physics/newton_physics.html
Each invocation chooses one engine before starting the timeline. No fallback.
"""
from __future__ import annotations

import importlib.metadata
import numpy as np


def run(spec, emit, record):
    installed = importlib.metadata.version("isaacsim")
    if not installed.startswith("6.2."):
        raise RuntimeError(f"Isaac Sim 6.2 is required; installed runtime is {installed}")
    if spec["task"] != "cube-drop" or spec["policy"] != "passive":
        raise ValueError("Isaac Physics Lab only supports passive cube-drop")
    # Omniverse/pxr modules must only be imported after SimulationApp exists.
    from isaacsim.simulation_app import SimulationApp
    # Return to the worker after shutdown so it can persist result.json.
    app = SimulationApp({"headless": True, "fast_shutdown": False,
                         "disable_viewport_updates": True, "enable_crashreporter": False})
    episodes, trajectory = [], []
    try:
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
            body = RigidPrim("/World/Cube")
            app.update()
            timeline.play()
            app.update()
            if not body.is_physics_tensor_entity_valid():
                raise RuntimeError("Physics body tensor view did not initialize")
            initial, _ = body.get_world_poses()
            warmup_steps = SimulationManager.get_num_physics_steps()
            simulation_device = str(SimulationManager.get_device())
            record(trajectory, episode, 0, initial.numpy()[0])
            emit("log", level="info", message=f"Isaac Sim {installed}, active backend={SimulationManager.get_active_physics_engine()}; running real cube contact test")
            previous_z = float(initial.numpy()[0, 2])
            speed = 0.0
            for step in range(1, spec["max_steps"] + 1):
                SimulationManager.step(steps=1)
                positions, _ = body.get_world_poses()
                pos = positions.numpy()[0]
                if not np.all(np.isfinite(pos)):
                    raise RuntimeError("Non-finite Isaac physics state")
                speed = (float(pos[2]) - previous_z) * 60
                previous_z = float(pos[2])
                record(trajectory, episode, step, pos)
                if step % max(1, spec["max_steps"] // 20) == 0:
                    emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step, max_steps=spec["max_steps"], progress=(episode + step / spec["max_steps"]) / spec["episodes"])
            item = {"episode": episode + 1, "seed": spec["seed"] + episode, "reward": 0.0, "steps": spec["max_steps"], "success": bool(abs(previous_z - .25) < .04 and abs(speed) < .1), "terminated": False, "truncated": True, "final_height_m": previous_z,
                    "warmup_steps_observed": warmup_steps, "first_observed_height_m": float(initial.numpy()[0, 2])}
            episodes.append(item)
            emit("episode", **item)
            timeline.stop()
        return episodes, trajectory, {"isaacsim": installed}, {"active_physics_engine": spec["backend"], "time_step_seconds": 1 / 60,
            "simulation_device": simulation_device,
            "configured_initial_height_m": 2.0, "cube_size_m": .5, "mass_kg": 1.0,
            "success_definition": "Physics check: final cube center within 0.04 m of 0.25 m, vertical speed below 0.1 m/s.",
            "solver_settings": "Engine defaults; physical parameters shared, bitwise trajectory equality not asserted."}
    finally:
        app.close()
