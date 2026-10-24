"""Shared physical specification for an independent Panda-kinematic push task.

This is not a ManiSkill, LIBERO or RoboCasa benchmark implementation. Joint
frames/ranges follow the Panda chain; link collision geometry and inertias are
explicit primitive approximations shared by both engines. No robot assets are
downloaded. The rectangular tool is a rigid pusher, not a simulated grasp.
"""
from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET

import numpy as np

TASK_ID = "portable_panda_push_cube_v1"
ROBOT_ID = "panda_7dof_primitive_pusher_v1"
DT = 1 / 240
SUBSTEPS = 12
CONTROL_DT = DT * SUBSTEPS
CUBE_HALF = .025
TOOL_RADIUS = .016
SUCCESS_DISTANCE = .035
HOME = np.array([0., -.5, 0., -2.0, 0., 1.5, .7854])
# Local frame (translation, quaternion wxyz, joint limits, link mass).
JOINTS = [
    ((0, 0, .333), (1, 0, 0, 0), (-2.8973, 2.8973), 3.),
    ((0, 0, 0), (.7071067812, -.7071067812, 0, 0), (-1.7628, 1.7628), 3.),
    ((0, -.316, 0), (.7071067812, .7071067812, 0, 0), (-2.8973, 2.8973), 2.),
    ((.0825, 0, 0), (.7071067812, .7071067812, 0, 0), (-3.0718, -.0698), 2.),
    ((-.0825, .384, 0), (.7071067812, -.7071067812, 0, 0), (-2.8973, 2.8973), 2.),
    ((0, 0, 0), (.7071067812, .7071067812, 0, 0), (-.0175, 3.7525), 1.5),
    ((.088, 0, 0), (.7071067812, .7071067812, 0, 0), (-2.8973, 2.8973), .5),
]
KP = np.array([600., 600., 600., 600., 300., 250., 150.])
KD = np.array([50., 50., 50., 50., 25., 20., 15.])
FORCE_LIMIT = np.array([87., 87., 87., 87., 12., 12., 12.])
CAMERA_EYE = np.array([1.25, -1.15, .95])
CAMERA_TARGET = np.array([.35, 0, .30])


def _s(values):
    return " ".join(str(float(x)) for x in values)


def scene(seed: int, *, randomized: bool = True) -> dict:
    rng = np.random.default_rng(seed)
    xy = np.array([.40, 0.])
    if randomized:
        xy += rng.uniform([-.025, -.055], [.025, .055])
    yaw = float(rng.uniform(-.12, .12)) if randomized else 0.
    direction = np.array([np.cos(yaw), np.sin(yaw)])
    return {"cube_position_m": [*xy.tolist(), CUBE_HALF + .001],
            "goal_position_m": [*(xy + .16 * direction).tolist(), CUBE_HALF],
            "reference_yaw_rad": yaw, "cube_mass_kg": .08,
            "friction": .55, "seed": int(seed)}


def model_xml(settings: dict) -> str:
    root = ET.Element("mujoco", model=ROBOT_ID)
    ET.SubElement(root, "compiler", angle="radian", autolimits="true")
    ET.SubElement(root, "option", timestep=str(DT), gravity="0 0 -9.81", integrator="implicitfast")
    default = ET.SubElement(root, "default")
    ET.SubElement(default, "geom", friction=f"{settings['friction']} 0.005 0.0001", solref="0.008 1")
    world = ET.SubElement(root, "worldbody")
    ET.SubElement(world, "light", pos="0 -1 2", dir="0 0 -1", ambient=".35 .35 .35", diffuse=".9 .9 .9")
    forward = CAMERA_TARGET - CAMERA_EYE; forward /= np.linalg.norm(forward)
    right = np.cross(forward, [0, 0, 1]); right /= np.linalg.norm(right)
    up = np.cross(right, forward)
    ET.SubElement(world, "camera", name="overview", pos=_s(CAMERA_EYE), xyaxes=_s([*right, *up]), fovy="50")
    ET.SubElement(world, "geom", name="floor", type="plane", size="2 2 .1", rgba=".25 .30 .34 1")
    parent = ET.SubElement(world, "body", name="base")
    ET.SubElement(parent, "geom", type="cylinder", size=".08 .05", pos="0 0 .05", rgba=".55 .55 .6 1")
    for i, (pos, quat, limits, mass) in enumerate(JOINTS):
        parent = ET.SubElement(parent, "body", name=f"link{i+1}", pos=_s(pos), quat=_s(quat), gravcomp="1")
        ET.SubElement(parent, "joint", name=f"joint{i+1}", axis="0 0 1", range=_s(limits), damping="0.1", armature="0.05")
        end = JOINTS[i+1][0] if i < 6 else (0, 0, .14)
        # Nonzero short links still carry a physical collision sphere.
        if np.linalg.norm(end) > .001:
            ET.SubElement(parent, "geom", name=f"link{i+1}_geom", type="capsule", fromto=_s((0, 0, 0, *end)), size=".025", mass=str(mass), rgba=".75 .77 .8 1")
        else:
            ET.SubElement(parent, "geom", name=f"link{i+1}_geom", type="sphere", size=".03", mass=str(mass), rgba=".75 .77 .8 1")
    tool = ET.SubElement(parent, "body", name="tool", pos="0 0 .20", gravcomp="1")
    ET.SubElement(tool, "geom", name="tool_geom", type="box", size=_s([TOOL_RADIUS, .045, .02]), mass=".1", rgba=".15 .2 .25 1")
    ET.SubElement(tool, "site", name="tcp", size=".004")
    yaw = settings["reference_yaw_rad"]
    cube = ET.SubElement(world, "body", name="cube", pos=_s(settings["cube_position_m"]),
                         quat=_s([np.cos(yaw/2), 0, 0, np.sin(yaw/2)]))
    ET.SubElement(cube, "freejoint", name="cube_free")
    ET.SubElement(cube, "geom", name="cube_geom", type="box", size=_s([CUBE_HALF]*3), mass=str(settings["cube_mass_kg"]), rgba=".95 .25 .08 1")
    ET.SubElement(world, "site", name="goal", type="cylinder", pos=_s([*settings["goal_position_m"][:2], .001]), size=".035 .001", rgba=".1 .8 .25 .7")
    actuators = ET.SubElement(root, "actuator")
    for i in range(7):
        ET.SubElement(actuators, "position", name=f"drive{i+1}", joint=f"joint{i+1}", kp=str(KP[i]), kv=str(KD[i]), forcerange=_s([-FORCE_LIMIT[i], FORCE_LIMIT[i]]))
    # Arm self-collision is disabled in both engines. Arm links still collide
    # with the cube and floor normally.
    contact = ET.SubElement(root, "contact")
    robot_bodies = ["base", *[f"link{i}" for i in range(1, 8)], "tool"]
    for i, body1 in enumerate(robot_bodies):
        for body2 in robot_bodies[i+1:]:
            ET.SubElement(contact, "exclude", body1=body1, body2=body2)
    return ET.tostring(root, encoding="unicode")


class Kinematics:
    """MuJoCo FK/Jacobians only; no stepping when IsaacSim owns physics."""
    def __init__(self, settings):
        import mujoco
        self.mj = mujoco
        self.model = mujoco.MjModel.from_xml_string(model_xml(settings))
        self.data = mujoco.MjData(self.model)
        self.site = self.model.site("tcp").id
        self.lower = np.array([j[2][0] for j in JOINTS]) + .015
        self.upper = np.array([j[2][1] for j in JOINTS]) - .015
        yaw = settings["reference_yaw_rad"]
        self.rotation = np.array([[np.cos(yaw), np.sin(yaw), 0], [np.sin(yaw), -np.cos(yaw), 0], [0, 0, -1]])

    def forward(self, q):
        self.data.qpos[:7] = q
        self.mj.mj_forward(self.model, self.data)
        return self.data.site_xpos[self.site].copy()

    def solve(self, target, q, *, iterations=60):
        q = np.asarray(q, dtype=float).copy()
        jac = np.zeros((3, self.model.nv))
        jacr = np.zeros_like(jac)
        for _ in range(iterations):
            position_error = np.asarray(target) - self.forward(q)
            rotation = self.data.site_xmat[self.site].reshape(3, 3)
            rotation_error = .5 * sum(np.cross(rotation[:, i], self.rotation[:, i]) for i in range(3))
            error = np.r_[position_error, rotation_error * .3]
            if np.linalg.norm(error) < .0004:
                break
            self.mj.mj_jacSite(self.model, self.data, jac, jacr, self.site)
            j = np.vstack([jac[:, :7], jacr[:, :7] * .3])
            dq = j.T @ np.linalg.solve(j @ j.T + .0001*np.eye(6), error)
            q = np.clip(q + np.clip(dq, -.08, .08), self.lower, self.upper)
        residual = float(np.linalg.norm(np.asarray(target) - self.forward(q)))
        if residual > .008:
            raise ValueError(f"Unreachable Cartesian target: residual={residual:.4f} m")
        return q


def script_targets(settings):
    cube = np.asarray(settings["cube_position_m"], dtype=float)
    goal = np.asarray(settings["goal_position_m"], dtype=float)
    direction = goal[:2] - cube[:2]
    direction /= np.linalg.norm(direction)
    behind = cube.copy(); behind[:2] -= direction * .075; behind[2] = .027
    above = behind.copy(); above[2] = .16
    end = goal.copy(); end[:2] -= direction * (CUBE_HALF + TOOL_RADIUS - .003); end[2] = .027
    targets = []
    for start, finish, count in ((above, behind, 30), (behind, end, 70), (end, end, 20)):
        targets.extend(start + (finish-start)*(i+1)/count for i in range(count))
    return above, np.asarray(targets)


def retarget_targets(source_targets, source_scene, target_scene):
    """Transform EE *targets* through object reference frames, never actions."""
    src = np.asarray(source_scene["cube_position_m"], dtype=float)
    dst = np.asarray(target_scene["cube_position_m"], dtype=float)
    angle = target_scene["reference_yaw_rad"] - source_scene["reference_yaw_rad"]
    rotation = np.array([[np.cos(angle), -np.sin(angle), 0], [np.sin(angle), np.cos(angle), 0], [0, 0, 1]])
    return (np.asarray(source_targets) - src) @ rotation.T + dst


def quality(states, settings):
    cube = np.asarray(states["cube_position_m"])
    velocity = np.asarray(states["cube_velocity_m_s"])
    distance = float(np.linalg.norm(cube[-1, :2] - np.asarray(settings["goal_position_m"])[:2]))
    moved = float(np.linalg.norm(cube[-1, :2] - cube[0, :2]))
    finite = all(np.isfinite(np.asarray(v)).all() for v in states.values())
    success = bool(finite and distance <= SUCCESS_DISTANCE and moved >= .09
                   and abs(cube[-1, 2] - CUBE_HALF) <= .025
                   and np.linalg.norm(velocity[-1]) < .12)
    return {"accepted": success, "native_success": success, "finite": bool(finite),
            "goal_distance_m": distance, "cube_displacement_m": moved,
            "final_cube_speed_m_s": float(np.linalg.norm(velocity[-1])),
            "success_definition": "cube XY goal distance <= 0.035 m, moved >= 0.09 m, center height 0.025 +/- 0.025 m, speed < 0.12 m/s"}


def task_identity():
    payload = {"task_id": TASK_ID, "robot_id": ROBOT_ID, "joints": JOINTS,
               "dt": DT, "substeps": SUBSTEPS, "cube_half": CUBE_HALF,
               "tool_radius": TOOL_RADIUS, "kp": KP.tolist(), "kd": KD.tolist(),
               "force_limits": FORCE_LIMIT.tolist(), "success_distance_m": SUCCESS_DISTANCE,
               "shared_mjcf": model_xml(scene(0, randomized=False)),
               "minimum_displacement_m": .09, "maximum_final_speed_m_s": .12}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
