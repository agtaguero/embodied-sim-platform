"""A deliberately bounded native compiler for the portable Panda push template."""
from __future__ import annotations

import math
import random
from copy import deepcopy

from fastapi import HTTPException

from ..generation.portable.task import TASK_ID, ROBOT_ID, CAMERA_EYE, CAMERA_TARGET, DT
from ..resources.models import ResourceContent
from ..resources.service import reference

ASSETS = {
    "robot": {"asset_type": "robot", "format": "primitive", "declared_properties": {"builtin_id": ROBOT_ID}},
    "cube": {"asset_type": "object", "format": "primitive", "declared_properties": {"shape": "box", "half_size_m": [.025, .025, .025]}},
    "goal": {"asset_type": "object", "format": "primitive", "declared_properties": {"shape": "goal_marker", "radius_m": .035}},
    "floor": {"asset_type": "environment", "format": "primitive", "declared_properties": {"shape": "plane"}},
}
CAMERAS = [{"name": "overview", "position": CAMERA_EYE.tolist(), "target": CAMERA_TARGET.tolist(), "fov_deg": 50.}]
LIGHTS = [{"name": "main", "position": [0., -1., 2.], "color": [.9, .9, .9], "intensity": 1.}]
PHYSICS = {"engine": "mujoco", "gravity_m_s2": [0., 0., -9.81], "timestep_seconds": DT, "friction": .55}
RULE = {"rule": "portable_push_quality_v1", "parameters": {}}
LIMITATIONS = ["Panda 七关节运动链，碰撞与惯性采用 primitive 近似，末端为刚性推板",
               "独立配置试运行，不是官方 Benchmark、模型评测或数据发布",
               "机器人自碰撞关闭、机械臂重力补偿；仅支持固定全景相机和光照",
               "只支持一个方块和平面；随机化仅支持 cube/goal 的 position.x，最多尝试32次"]


def reject(condition, message):
    if condition:
        raise HTTPException(422, "此原生模板不支持：" + message)


def asset_data(node):
    return ResourceContent.model_validate({"kind": "asset", "name": node, "data": ASSETS[node]}).data


def create_template(resources, name):
    with resources.repository.transaction():
        assets = {node: resources._create({"kind": "asset", "name": f"{name} · {node}", "data": data})
                  for node, data in ASSETS.items()}
        objects = []
        for node, position in {"robot": [0., 0., 0.], "cube": [.4, 0., .026],
                               "goal": [.56, 0., .025], "floor": [0., 0., 0.]}.items():
            objects.append({"node_id": node, "asset": reference(assets[node]), "position": position,
                            "roles": [node], "parameters": {"mass_kg": .08} if node == "cube" else {}})
        scene = resources._create({"kind": "scene", "name": name + " · 场景", "data": {
            "objects": objects, "cameras": CAMERAS, "lights": LIGHTS, "physics": PHYSICS,
            "randomization": [{"node_id": "cube", "parameter": "position.x", "minimum": .375, "maximum": .425}],
            "constraints": [{"kind": "minimum_distance", "nodes": ["cube", "robot"], "value": .3},
                            {"kind": "above_support", "nodes": ["cube", "floor"], "value": .025}]}})
        task = resources._create({"kind": "task", "name": name, "description": "；".join(LIMITATIONS), "data": {
            "scene": reference(scene), "instruction": "将方块推到绿色目标区域", "template_id": TASK_ID,
            "robot_node_id": "robot", "control_mode": "joint_position", "observation_mode": "state_rgb_overview",
            "initialization": {"mode": "sampled", "parameters": {}}, "success": RULE,
            "termination": {"rule": "time_limit", "parameters": {}}, "max_steps": 120}})
    return {"assets": assets, "scene": scene, "task": task, "limitations": LIMITATIONS}


def resolve(resources, ref, kind):
    reject(ref["kind"] != kind, f"需要 {kind} 精确版本引用")
    item = resources.get(ref["resource_id"], ref["version_id"])
    if reference(item) != ref:
        raise HTTPException(409, "资源引用与版本摘要不一致")
    return item


def compile_task(resources, ref):
    task = resolve(resources, ref, "task")
    data = task["data"]
    expected = {"template_id": TASK_ID, "category": "manipulation", "robot_node_id": "robot",
                "control_mode": "joint_position", "observation_mode": "state_rgb_overview",
                "success": RULE, "failure": None, "reward": None,
                "termination": {"rule": "time_limit", "parameters": {}}}
    for key, value in expected.items():
        reject(data[key] != value, "任务字段 " + key)
    reject(data["max_steps"] > 120, "超过120控制步的时限")
    reject(data["initialization"]["parameters"] != {} or data["initialization"]["mode"] not in {"fixed", "sampled"}, "初始化规则")
    scene = resolve(resources, data["scene"], "scene")
    sd = scene["data"]
    reject(sd["cameras"] != CAMERAS or sd["lights"] != LIGHTS, "相机或灯光配置")
    reject(set(sd["physics"]) != set(PHYSICS), "物理参数字段")
    for key, value in PHYSICS.items():
        if key != "friction":
            reject(sd["physics"][key] != value, "物理参数 " + key)
    friction = sd["physics"]["friction"]
    reject(type(friction) not in (int, float) or not .2 <= friction <= .9, "摩擦系数必须在[0.2,0.9]")
    nodes = {node["node_id"]: node for node in sd["objects"]}
    reject(set(nodes) != set(ASSETS), "节点集合必须为robot/cube/goal/floor")
    for node_id, node in nodes.items():
        asset = resolve(resources, node["asset"], "asset")
        reject(asset["data"] != asset_data(node_id), "资产几何或机器人定义 " + node_id)
        reject(node["adaptation"] is not None, "显式资产适配声明")
        reject(node["quaternion"] != [1., 0., 0., 0.] or node["roles"] != [node_id], "节点朝向或角色 " + node_id)
        reject(set(node["parameters"]) != ({"mass_kg"} if node_id == "cube" else set()), "节点参数 " + node_id)
    for node_id in ("robot", "floor"):
        reject(nodes[node_id]["position"] != [0., 0., 0.], "机器人基座或地面移动")
    mass = nodes["cube"]["parameters"]["mass_kg"]
    reject(type(mass) not in (int, float) or not .03 <= mass <= .2, "方块质量必须在[0.03,0.2]kg")
    for rule in sd["randomization"]:
        reject(rule["node_id"] not in {"cube", "goal"} or rule["parameter"] != "position.x", "随机化仅接受cube/goal的position.x")
        lo, hi = ((.35, .45) if rule["node_id"] == "cube" else (.48, .65))
        reject(not lo <= rule["minimum"] <= rule["maximum"] <= hi, "随机化范围超出工作空间")
    reject(data["initialization"]["mode"] == "fixed" and bool(sd["randomization"]), "fixed初始化带随机化")
    # Validate the unsampled scene too; an invalid edit must not be hidden by sampling.
    settings_from_scene(sd, 0, constraints=False)
    return task, scene


def settings_from_scene(sd, seed, *, constraints=True):
    nodes = {node["node_id"]: node for node in sd["objects"]}
    cube, goal = nodes["cube"]["position"], nodes["goal"]["position"]
    reject(not (.35 <= cube[0] <= .45 and abs(cube[1]) <= .055 and cube[2] == .026), "方块位置超出工作空间")
    reject(not (.48 <= goal[0] <= .65 and goal[1] == cube[1] and goal[2] == .025 and .10 <= goal[0] - cube[0] <= .22), "目标必须位于方块X正方向0.10–0.22m且同Y")
    if constraints:
        for rule in sd["constraints"]:
            left, right = (nodes[name]["position"] for name in rule["nodes"])
            ok = (math.dist(left, right) >= rule["value"] if rule["kind"] == "minimum_distance"
                  else left[2] - right[2] >= rule["value"])
            reject(not ok, "采样不满足约束 " + rule["kind"])
    return {"cube_position_m": cube, "goal_position_m": goal, "reference_yaw_rad": 0.,
            "cube_mass_kg": nodes["cube"]["parameters"]["mass_kg"], "friction": sd["physics"]["friction"], "seed": seed}


def sample_settings(scene, seed):
    rng = random.Random(seed)
    for attempt in range(32):
        sd = deepcopy(scene["data"])
        nodes = {node["node_id"]: node for node in sd["objects"]}
        for rule in sd["randomization"]:
            nodes[rule["node_id"]]["position"][0] = rng.uniform(rule["minimum"], rule["maximum"])
        try:
            return settings_from_scene(sd, seed), attempt + 1
        except HTTPException:
            if not sd["randomization"]:
                raise
    raise HTTPException(422, "32次采样均不满足工作空间或场景约束；请修改配置")


def check_native_constraints(scene, settings, observation):
    """Check saved physical state too; small contact penetration is explicit."""
    positions = {node["node_id"]: node["position"] for node in scene["data"]["objects"]}
    positions["cube"] = observation["cube_position_m"]
    positions["goal"] = settings["goal_position_m"]
    results = []
    for rule in scene["data"]["constraints"]:
        left, right = (positions[name] for name in rule["nodes"])
        measured = math.dist(left, right) if rule["kind"] == "minimum_distance" else left[2] - right[2]
        tolerance = .001
        passed = measured + tolerance >= rule["value"]
        results.append({"constraint": rule, "measured_m": measured, "tolerance_m": tolerance, "passed": passed})
        reject(not passed, "原生settling后初态不满足约束 " + rule["kind"])
    return results
