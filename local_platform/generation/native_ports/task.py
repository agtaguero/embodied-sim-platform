"""Explicit ManiSkill 3.0.1 PushCube/Panda task contract for engine ports.

The original meshes, inertias, joint frames, collision exclusions, scene sizes,
controller units and success predicate are preserved. Contact solvers and
renderers are engine specific; a port is never an official SAPIEN score.
"""
from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np

from .assets import read_manifest

DT, CONTROL_DT, SUBSTEPS = .01, .05, 5
HOME = np.array([0, np.pi / 8, 0, -5 * np.pi / 8, 0, 3 * np.pi / 4, np.pi / 4, .04, .04])
JOINTS = [f"panda_joint{i}" for i in range(1, 8)] + ["panda_finger_joint1", "panda_finger_joint2"]
CAMERA_EYE, CAMERA_TARGET = np.array([.3, 0, .6]), np.array([-.1, 0, .1])


def text(value):
    return " ".join(format(float(x), ".17g") for x in value)


def rpy_quaternion(rpy):
    r, p, y = np.asarray(rpy) / 2
    cr, cp, cy, sr, sp, sy = np.cos(r), np.cos(p), np.cos(y), np.sin(r), np.sin(p), np.sin(y)
    return [cr*cp*cy+sr*sp*sy, sr*cp*cy-cr*sp*sy, cr*sp*cy+sr*cp*sy, cr*cp*sy-sr*sp*cy]


def scene(seed):
    rng = np.random.default_rng(seed)
    cube = np.r_[rng.uniform(-.1, .1, 2), .02]
    qpos = HOME + rng.normal(0, .02, 9)
    qpos[-2:] = .04
    return {"cube_position_m": cube.tolist(), "goal_position_m": [cube[0] + .2, cube[1], .001],
            "initial_qpos": qpos.tolist(), "sampling": "same support/noise as native task; explicit NumPy stream, not native seed-equivalent"}


def success(cube, goal):
    cube, goal = np.asarray(cube), np.asarray(goal)
    return bool(np.isfinite(cube).all() and np.linalg.norm(cube[:2] - goal[:2]) < .1 and cube[2] < .025)


def drive_targets(action):
    action = np.asarray(action, dtype=float)
    if action.shape != (8,) or not np.isfinite(action).all():
        raise ValueError("Native Panda pd_joint_pos command must have 8 finite components")
    # Native PDJointPosMimicController maps normalized gripper [-1,1] to [-.01,.04].
    finger = (np.clip(action[7], -1, 1) + 1) * .025 - .01
    return np.r_[action[:7], finger, finger]


def model_xml(directory, settings, expected_sha256=None):
    import mujoco
    directory = Path(directory)
    manifest, _ = read_manifest(directory, expected_sha256)
    urdf = ET.parse(directory / "panda.urdf").getroot()
    compiler = ET.SubElement(urdf, "mujoco")
    ET.SubElement(compiler, "compiler", meshdir=str(directory), discardvisual="false", fusestatic="false", strippath="false")
    spec = mujoco.MjSpec.from_string(ET.tostring(urdf, encoding="unicode"))
    spec.compile()
    root = ET.fromstring(spec.to_xml())
    root.set("model", "maniskill_pushcube_panda_port_v1")
    root.find("compiler").set("texturedir", str(directory))
    ET.SubElement(root, "option", timestep=str(DT), integrator="implicitfast", gravity="0 0 -9.81", iterations="50")
    default = ET.SubElement(root, "default")
    ET.SubElement(default, "geom", friction=".3 0.005 0.0001", condim="3")
    world, assets = root.find("worldbody"), root.find("asset")
    base = world.find("body")
    base.set("pos", "-.615 0 0")
    # Restore unrounded source inertias and joint frames after XML serialization.
    for link in urdf.findall("link"):
        body = base if link.get("name") == base.get("name") else base.find(f".//body[@name='{link.get('name')}']")
        if body is None:
            raise ValueError("Native robot link disappeared in conversion")
        body.set("gravcomp", "1")
        inertial = link.find("inertial")
        if inertial is not None:
            old = body.find("inertial")
            if old is not None:
                body.remove(old)
            origin, inertia = inertial.find("origin"), inertial.find("inertia")
            if origin is not None and np.any(np.fromstring(origin.get("rpy", "0 0 0"), sep=" ")):
                raise ValueError("This asset contract expects link-frame inertias")
            ET.SubElement(body, "inertial", pos=origin.get("xyz", "0 0 0") if origin is not None else "0 0 0",
                          mass=inertial.find("mass").get("value"),
                          fullinertia=" ".join(inertia.get(k) for k in ("ixx", "iyy", "izz", "ixy", "ixz", "iyz")))
    for joint in urdf.findall("joint"):
        body = base.find(f".//body[@name='{joint.find('child').get('link')}']")
        origin = joint.find("origin")
        if body is not None and origin is not None:
            body.set("pos", origin.get("xyz", "0 0 0"))
            body.set("quat", text(rpy_quaternion(np.fromstring(origin.get("rpy", "0 0 0"), sep=" "))))
    for joint in base.iter("joint"):
        joint.set("damping", "0")
        joint.set("actuatorfrcrange", "-100 100")
    collision_geoms = []
    for index, geom in enumerate(base.iter("geom")):
        geom.set("name", f"robot_geom_{index}")
        if geom.get("contype", "1") != "0":
            geom.set("rgba", "0 0 0 0")
            collision_geoms.append(geom)
    for name in ("panda_leftfinger", "panda_rightfinger"):
        for geom in base.find(f".//body[@name='{name}']").findall("geom"):
            if geom.get("contype", "1") != "0":
                geom.set("friction", "2 .005 .0001")
    contact = ET.SubElement(root, "contact")
    pairs = {tuple(sorted((x.get("link1"), x.get("link2"))))
             for x in ET.parse(directory / "panda.srdf").getroot().findall("disable_collisions")}
    for first, second in sorted(pairs):
        ET.SubElement(contact, "exclude", body1=first, body2=second)
    ET.SubElement(world, "geom", name="table_collision", type="box", size=".6045 1.209 .45982145",
                  pos="-.12 0 -.45982145", rgba="0 0 0 0")
    ET.SubElement(world, "geom", name="ground", type="plane", size="50 50 .1", pos="0 0 -.9196429", rgba=".3 .3 .3 1")

    def material(entry):
        name = Path(entry["mesh"]).stem
        attributes = {"name": name, "rgba": text(entry["rgba"])}
        if entry["texture"]:
            ET.SubElement(assets, "texture", name=name, type="2d", file=entry["texture"])
            attributes["texture"] = name
        ET.SubElement(assets, "material", **attributes)
        return name

    for entry in manifest["robot_visuals"]:
        name = material(entry)
        for geom in base.iter("geom"):
            if geom.get("mesh") == name:
                geom.set("material", name)
                geom.attrib.pop("rgba", None)
    # Native table visual has a 90deg local rotation plus 90deg actor rotation.
    table = ET.SubElement(world, "body", name="table_visual", pos="-.12 0 -.9196429", quat="0 0 0 1")
    for entry in manifest["table_visuals"]:
        name = material(entry)
        ET.SubElement(assets, "mesh", name=name, file=entry["mesh"], scale="1.75 1.75 1.75")
        ET.SubElement(table, "geom", type="mesh", mesh=name, material=name, contype="0", conaffinity="0", group="1")
    cube = ET.SubElement(world, "body", name="cube", pos=text(settings["cube_position_m"]))
    ET.SubElement(cube, "freejoint", name="cube_joint")
    ET.SubElement(cube, "geom", name="cube_geom", type="box", size=".02 .02 .02", mass=".064", rgba=text(np.array([12,42,160,255])/255))
    goal = settings["goal_position_m"]
    for index, radius in enumerate((.1, .075, .05, .025)):
        ET.SubElement(world, "geom", name=f"goal_ring_{index}", type="cylinder", size=f"{radius} .000005",
                      pos=text([goal[0], goal[1], goal[2]+index*.00002]), rgba="1 0 0 1" if index%2==0 else "1 1 1 1",
                      contype="0", conaffinity="0", group="1")
    actuator = ET.SubElement(root, "actuator")
    for name in JOINTS:
        ET.SubElement(actuator, "position", name=name, joint=name, kp="1000", kv="100", forcerange="-100 100")
    # Match native camera pose and 90-degree vertical field of view.
    z = CAMERA_EYE - CAMERA_TARGET; z /= np.linalg.norm(z)
    x = np.cross([0,0,1], z); x /= np.linalg.norm(x)
    y = np.cross(z, x)
    ET.SubElement(world, "camera", name="base_camera", pos=text(CAMERA_EYE), xyaxes=text(np.r_[x,y]), fovy="90")
    ET.SubElement(world, "light", pos="0 0 3", dir="0 0 -1", diffuse=".8 .8 .8")
    return ET.tostring(root, encoding="unicode")
