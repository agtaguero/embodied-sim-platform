"""Strict task contract for native seven-joint, position-controlled pushing."""
from __future__ import annotations

from copy import deepcopy
import math
import re

from local_platform.resources.models import TaskData, SceneData

TEMPLATE_ID = "composed_panda_push_v1"
MAX_CONTROL_STEPS = 600
DEFAULT_INITIALIZATION = {
    "joint_names": [f"joint{i}" for i in range(1, 8)],
    "actuator_names": [f"actuator{i}" for i in range(1, 8)],
    "initial_joint_positions": [0., -.4, 0., -2., 0., 1.6, .7853981633974483],
    "tcp_body_name": "hand", "tcp_offset_m": [0., 0., .1034],
    "tcp_quaternion": [0., 1., 0., 0.],
    "auxiliary_controls": {"actuator8": 0.},
    "object_body_name": "root", "goal_body_name": "root",
    "integrator": "implicitfast", "control_substeps": 10, "settle_steps": 500,
    "approach_height_m": .12, "push_contact_offset_m": .033,
    "push_speed_m_s": .05,
}
DEFAULT_SUCCESS = {"tolerance_m": .035, "min_displacement_m": .05,
                   "height_tolerance_m": .015, "max_linear_speed_m_s": .03}


def default_task_data(scene_ref, robot_node_id, object_node_id, goal_node_id):
    return TaskData.model_validate({"scene": scene_ref, "instruction": "将物体推到目标区域",
        "template_id": TEMPLATE_ID, "robot_node_id": robot_node_id,
        "control_mode": "joint_position", "observation_mode": "state_rgb_overview",
        "initialization": {"mode": "sampled", "parameters": deepcopy(DEFAULT_INITIALIZATION)},
        "success": {"rule": "object_near_goal", "parameters": {**DEFAULT_SUCCESS,
            "object_node_id": object_node_id, "goal_node_id": goal_node_id}},
        "termination": {"rule": "time_limit", "parameters": {}}, "max_steps": 360,
    }).model_dump(mode="json")


def number(value, name, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be finite within [{low}, {high}]")
    return float(value)


def integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer within [{low}, {high}]")
    return value


def _name(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError(f"{label} must be a source-local name without node prefix")
    return value


def validate_task(data, scene_data):
    data = TaskData.model_validate(data).model_dump(mode="json")
    scene = SceneData.model_validate(scene_data).model_dump(mode="json")
    for key, expected in {"template_id": TEMPLATE_ID, "category": "manipulation",
            "control_mode": "joint_position", "observation_mode": "state_rgb_overview",
            "failure": None, "reward": None,
            "termination": {"rule": "time_limit", "parameters": {}}}.items():
        if data[key] != expected:
            raise ValueError(f"Unsupported composed task {key}")
    integer(data["max_steps"], "max_steps", 1, MAX_CONTROL_STEPS)
    initialization = data["initialization"]
    if initialization["mode"] not in {"fixed", "sampled"}:
        raise ValueError("Initialization mode must be fixed or sampled; saved state uses an instance snapshot")
    if initialization["mode"] == "fixed" and scene["randomization"]:
        raise ValueError("Fixed initialization cannot contain scene randomization")
    p = initialization["parameters"]
    if set(p) != set(DEFAULT_INITIALIZATION):
        raise ValueError("Initialization parameters must contain exactly the native controller binding fields")
    for key in ("joint_names", "actuator_names"):
        if not isinstance(p[key], list) or len(p[key]) != 7 or len(set(p[key])) != 7:
            raise ValueError(f"{key} must contain seven unique source-local names")
        for value in p[key]:
            _name(value, key)
    for key, length, bounds in (("initial_joint_positions", 7, (-6.3, 6.3)),
            ("tcp_offset_m", 3, (-.3, .3)), ("tcp_quaternion", 4, (-1., 1.))):
        if not isinstance(p[key], list) or len(p[key]) != length:
            raise ValueError(f"{key} requires {length} values")
        for value in p[key]:
            number(value, key, *bounds)
    if not math.isclose(sum(v*v for v in p["tcp_quaternion"]), 1., abs_tol=1e-6):
        raise ValueError("tcp_quaternion must be a unit wxyz quaternion")
    for key in ("tcp_body_name", "object_body_name", "goal_body_name"):
        _name(p[key], key)
    auxiliary = p["auxiliary_controls"]
    if not isinstance(auxiliary, dict) or len(auxiliary) > 8 or set(auxiliary) & set(p["actuator_names"]):
        raise ValueError("auxiliary_controls must contain at most eight distinct non-arm actuator names")
    for key, value in auxiliary.items():
        _name(key, "auxiliary actuator")
        number(value, "auxiliary control", -1000, 1000)
    if p["integrator"] != "implicitfast":
        raise ValueError("Native push requires the explicitly selected implicitfast integrator")
    integer(p["control_substeps"], "control_substeps", 1, 25)
    integer(p["settle_steps"], "settle_steps", 100, 1000)
    for key, low, high in (("approach_height_m", .06, .2), ("push_contact_offset_m", .015, .08),
                          ("push_speed_m_s", .015, .1)):
        number(p[key], key, low, high)
    success = data["success"]
    if success["rule"] != "object_near_goal" or set(success["parameters"]) != set(DEFAULT_SUCCESS) | {"object_node_id", "goal_node_id"}:
        raise ValueError("Success must use object_near_goal with the exact bounded predicate parameters")
    s = success["parameters"]
    for key, low, high in (("tolerance_m", .005, .05), ("min_displacement_m", .02, .2),
                          ("height_tolerance_m", .002, .025), ("max_linear_speed_m_s", .005, .05)):
        number(s[key], key, low, high)
    nodes = {node["node_id"] for node in scene["objects"]}
    bindings = [data["robot_node_id"], s["object_node_id"], s["goal_node_id"]]
    if len(set(bindings)) != 3 or any(node not in nodes for node in bindings):
        raise ValueError("Robot, object and goal bindings require three distinct scene nodes")
    for rule in scene["randomization"]:
        if rule["node_id"] not in {s["object_node_id"], s["goal_node_id"]}:
            raise ValueError("Only object and goal nodes may be randomized by this task")
    return data
