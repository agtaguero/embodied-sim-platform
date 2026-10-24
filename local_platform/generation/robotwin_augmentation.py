"""Strict source schema and dense-step derivation for stack_blocks_two clean."""
from __future__ import annotations

import numpy as np

from .dataset import read_episode, read_manifest
from .native_augmentation import validate_source_manifest

ADAPTER = "robotwin-stack-blocks-two-dense-fk.v1"
TASK = "stack_blocks_two"
END_CONDITION = "all source physics steps retargeted; native plan/joint-limit/task-success checks pass; no task expert execution"
FIELDS = ("joint_drive_position", "joint_drive_velocity", "feedforward_force")


def source_reasons(recipe, metadata, arrays):
    reasons = []
    profile, provenance = metadata.get("profile", {}), metadata.get("provenance", {})
    if recipe["task_id"] != TASK or metadata.get("task_id") != TASK:
        return ["RoboTwin 扩增只支持 stack_blocks_two 的同任务示范"]
    if provenance.get("provider") != "robotwin_expert" or provenance.get("sampling_preset") != "clean":
        reasons.append("RoboTwin 扩增需要原生专家 clean 源；旧来源或递归扩增没有状态重建适配器")
    if not isinstance(provenance.get("seed"), int) or not provenance.get("source", {}).get("revision"):
        reasons.append("RoboTwin 源缺少固定源码版本或可重复 seed")
    for key in ("benchmark_id", "backend_id", "robot_id", "control_mode"):
        if profile.get(key) != recipe.get(key):
            reasons.append("RoboTwin 源绑定不一致：" + key)
    order = profile.get("joint_order", [])
    if len(order) != 38 or len(set(order)) != 38:
        reasons.append("RoboTwin 源不是固定 aloha-agilex 全部 38 关节")
    required_joints = [f"entity0:{side}_joint{i}" for side in ("fl", "fr") for i in range(1, 9)]
    if not set(required_joints) <= set(order):
        reasons.append("RoboTwin 源缺少双臂/夹爪的显式关节映射")
    t = metadata.get("T", 0)
    shapes = {"obs__joint_position": (t + 1, 38), "obs__joint_velocity": (t + 1, 38),
              "state__robot_base_pose_wxyz": (t + 1, 1, 7),
              "command__valid_substeps": (t, 15)}
    actors = profile.get("state_actor_order", [])
    if not isinstance(actors, list) or len(actors) < 2 or len(set(actors)) != len(actors):
        reasons.append("RoboTwin 源缺少完整 actor 顺序")
    shapes["state__actor_pose_wxyz"] = (t + 1, len(actors), 7)
    for field in FIELDS:
        shapes["command__" + field] = (t, 15, 38)
        command = profile.get("command_fields", {}).get(field, {})
        if command.get("joint_order") != order or command.get("chunk_shape") != [15, 38]:
            reasons.append("RoboTwin 源命令顺序/子步语义不完整：" + field)
    for key, shape in shapes.items():
        if key not in arrays or arrays[key].shape != shape or not np.isfinite(arrays[key]).all():
            reasons.append("RoboTwin 源字段形状或数值无效：" + key)
    mask = arrays.get("command__valid_substeps")
    if mask is not None and mask.shape == (t, 15):
        counts = mask.sum(axis=1)
        if (mask.dtype != np.bool_ or np.any(counts <= 0)
                or not np.array_equal(mask, np.arange(15)[None] < counts[:, None])
                or (len(counts) > 1 and np.any(counts[:-1] != 15))):
            reasons.append("RoboTwin 源必须保留每个物理子步，只有最后窗口可部分填充")
        else:
            frequency = profile.get("physics_frequency_hz")
            if not isinstance(frequency, (int, float)) or not np.isfinite(frequency) or not 249.99 < frequency < 250.01:
                reasons.append("RoboTwin 源物理频率不是注册的 250 Hz")
                return reasons
            expected = np.r_[0, np.cumsum(counts)] / frequency * 1e9
            if ("sim_time_ns" not in arrays or arrays["sim_time_ns"].shape != (t + 1,)
                    or not np.allclose(arrays["sim_time_ns"], expected, rtol=0, atol=2)):
                reasons.append("RoboTwin 源物理时间与全部子步不一致")
    if metadata.get("quality", {}).get("native_success") is not True:
        reasons.append("RoboTwin 扩增要求源通过原生成功判据")
    return reasons


def load_source(spec, index):
    source = spec["source"]
    manifest = read_manifest(source["directory"])
    if manifest["sha256"] != source["manifest"]["sha256"]:
        raise ValueError("RoboTwin augmentation source manifest changed")
    validate_source_manifest(manifest)
    entry = manifest["episodes"][index % len(manifest["episodes"])]
    metadata, arrays = read_episode(source["directory"], entry["path"])
    if (entry["sha256"] != metadata["sha256"] or entry["source_family_id"] != metadata["source_family_id"]
            or metadata["split"] != spec["request"]["split"] or metadata["split"] not in {"TRAIN", "DEV"}):
        raise ValueError("RoboTwin source episode identity/family/split changed")
    reasons = source_reasons(spec["recipe"], metadata, arrays)
    if reasons:
        raise ValueError("; ".join(reasons))
    return metadata, arrays


def dense_commands(arrays):
    mask = arrays["command__valid_substeps"]
    indices = np.argwhere(mask).astype(np.int32)
    return {field: arrays["command__" + field][mask].copy() for field in FIELDS}, indices


def scene_translation(seed):
    delta = np.r_[np.random.default_rng(seed).uniform(-.012, .012, 2), 0.]
    if np.linalg.norm(delta) < .005:
        delta[0] = .008
    return delta


def home_blend(position, home_position):
    """Keep native home unchanged; reach the full object-frame offset before grasp."""
    blend = np.clip(np.linalg.norm(np.asarray(position) - home_position) / .15, 0, 1)
    return float(blend * blend * (3 - 2 * blend))


def source_segments(dense, joint_order, object_sides):
    """Derive the two native pick/place intervals from recorded gripper requests."""
    grips = []
    for side in ("fl", "fr"):
        grips.append(np.clip((dense["joint_drive_position"][:, joint_order.index(f"entity0:{side}_joint7")] + .01) / .055, 0, 1))
    grips = np.stack(grips, axis=1)
    events = []
    for side in range(2):
        closed = grips[:, side] < .2
        starts = np.flatnonzero(np.diff(closed.astype(np.int8), prepend=0) == 1)
        stops = np.flatnonzero(np.diff(closed.astype(np.int8), append=0) == -1) + 1
        events.extend((int(start), int(stop), side) for start, stop in zip(starts, stops))
    events.sort()
    if (len(events) != 2 or [event[2] for event in events] != list(object_sides)
            or events[0][1] >= events[1][0] or events[-1][1] >= len(grips)):
        raise ValueError("Source has no unambiguous block1/block2 gripper phases")
    a, b = events
    boundaries = [(0, a[0], "block1_approach"), (a[0], a[1], "block1_gripper_closed"),
                  (a[1], b[0], "block2_approach"), (b[0], b[1], "block2_gripper_closed"),
                  (b[1], len(grips), "release_and_retreat")]
    phases = np.zeros(len(grips), np.int32)
    for phase, (start, stop, _) in enumerate(boundaries):
        phases[start:stop] = phase
    return phases, grips, boundaries


def compare_initial(profile, arrays, actual):
    errors = {}
    for key in ("obs__joint_position", "obs__joint_velocity", "state__actor_pose_wxyz", "state__robot_base_pose_wxyz"):
        if actual[key].shape != arrays[key][0].shape:
            raise ValueError("RoboTwin seeded source state shape differs: " + key)
        error = float(np.max(np.abs(actual[key] - arrays[key][0])))
        errors[key] = error
        if error > 2e-4:
            raise ValueError("RoboTwin seeded source initial state differs: " + key)
    return errors


def compare_checkpoint(before, after):
    """Verify same-scene restoration independently of the older source schema."""
    if before.keys() != after.keys():
        raise ValueError("RoboTwin checkpoint state fields changed")
    errors = {}
    for key, expected in before.items():
        actual = after[key]
        if actual.shape != expected.shape or not np.isfinite(actual).all():
            raise ValueError("RoboTwin checkpoint state shape/value differs: " + key)
        error = float(np.max(np.abs(actual - expected)))
        errors[key] = error
        if error > 2e-6:
            raise ValueError("RoboTwin checkpoint restoration differs: " + key)
    return errors
