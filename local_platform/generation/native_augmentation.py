"""Explicit source semantics for native demonstration retargeting.

This module contains no simulator imports. Legacy joint-only ManiSkill sources
are admitted only through the pinned Panda FK adapter, never guessed as TCP data.
"""
from __future__ import annotations

import numpy as np

from .dataset import read_episode, read_manifest
from .native import array

ADAPTER = "maniskill-panda-object-frame-fk.v1"
TASKS = {"PushCube-v1": ("cube", "goal_region"), "PickCube-v1": ("cube", "goal_site")}
PROVIDERS = {"maniskill_native_augmentation", "robotwin_native_augmentation"}


def validate_source_manifest(manifest):
    if manifest.get("native_success_verified") is not True:
        raise ValueError("原生扩增要求平台原生执行验收的源数据集；导入的自声明成功标签不足以验证源语义")


def source_reasons(recipe, metadata, arrays):
    reasons = []
    if recipe["provider"] != "maniskill_native_augmentation":
        return ["原生扩增尚无该任务的源语义适配器"]
    task = recipe["task_id"]
    if task not in TASKS or metadata.get("task_id") != task:
        return ["原生扩增只接受注册任务的同任务示范"]
    profile, provenance = metadata.get("profile", {}), metadata.get("provenance", {})
    if provenance.get("provider") not in {"maniskill_motionplanning", "maniskill_native_augmentation"}:
        reasons.append("源示范没有已注册的原生状态与 Panda FK 语义")
    for key in ("benchmark_id", "backend_id", "robot_id", "control_mode"):
        if profile.get(key) != recipe.get(key):
            reasons.append("原生源示范的 " + key + " 与配方不一致")
    if provenance.get("runtime_version") != "3.0.1":
        reasons.append("源示范并非固定 ManiSkill 3.0.1 状态格式")
    if not isinstance(provenance.get("seed"), int):
        reasons.append("源示范缺少可重复原生初始化 seed")
    expected_order = [f"panda_joint{i}" for i in range(1, 8)] + ["panda_finger_joint1", "panda_finger_joint2"]
    if profile.get("observation_fields", {}).get("qpos", {}).get("joint_order") != expected_order:
        reasons.append("源示范关节顺序不符合固定 Panda FK 映射")
    command = profile.get("command_fields", {}).get("environment_action", {})
    if command.get("joint_order") != expected_order[:7] + ["gripper_mimic_normalized"] or command.get("mode") != "absolute_joint_position":
        reasons.append("源示范命令缺少可验证的绝对关节位置语义")
    fields = {"command__environment_action": (metadata.get("T", 0), 8),
              "obs__qpos": (metadata.get("T", 0) + 1, 9),
              "state__articulations_panda": (metadata.get("T", 0) + 1, 31)}
    fields.update({"state__actors_" + name: (metadata.get("T", 0) + 1, 13) for name in TASKS[task]})
    for name, shape in fields.items():
        if name not in arrays or arrays[name].shape != shape or not np.isfinite(arrays[name]).all():
            reasons.append("原生源示范字段缺失、形状错误或非有限：" + name)
    if arrays.get("command__environment_action", np.empty((0,))).shape == fields["command__environment_action"]:
        grip = arrays["command__environment_action"][:, -1]
        if len(grip) < 8 or not np.all(np.isin(grip, [-1., 1.])):
            reasons.append("源示范夹爪轨迹不能分段：只支持完整开/闭命令")
        elif task == "PickCube-v1" and (grip[0] != 1 or grip[-1] != -1 or np.count_nonzero(np.diff(grip)) != 1):
            reasons.append("PickCube 源必须包含唯一的张开到闭合抓取阶段")
        elif task == "PushCube-v1" and not np.all(grip == -1):
            reasons.append("PushCube 源必须保持原生闭合推杆夹爪")
    if metadata.get("quality", {}).get("native_success") is not True:
        reasons.append("原生扩增要求源轨迹通过原生成功判据")
    return reasons


def load_source(spec, index):
    source = spec["source"]
    manifest = read_manifest(source["directory"])
    if manifest["sha256"] != source["manifest"]["sha256"]:
        raise ValueError("Native augmentation source manifest changed")
    validate_source_manifest(manifest)
    entry = manifest["episodes"][index % len(manifest["episodes"])]
    metadata, arrays = read_episode(source["directory"], entry["path"])
    if metadata["sha256"] != entry["sha256"] or metadata["source_family_id"] != entry["source_family_id"]:
        raise ValueError("Native augmentation source episode identity changed")
    if metadata["split"] != spec["request"]["split"] or metadata["split"] not in {"TRAIN", "DEV"}:
        raise ValueError("Native augmentation must inherit TRAIN/DEV source split")
    reasons = source_reasons(spec["recipe"], metadata, arrays)
    if reasons:
        raise ValueError("; ".join(reasons))
    return metadata, arrays


def state_tree(template, arrays, frame=0):
    """Reconstruct leaves from live registered keys, never split flattened names."""
    mapping = {}
    def visit(value, path):
        if isinstance(value, dict):
            return {key: visit(child, path + [key]) for key, child in value.items()}
        expected = array(value)
        if not expected.size:
            return value
        name = "state__" + "_".join(path)
        if name in mapping:
            raise ValueError("Ambiguous flattened native state mapping")
        mapping[name] = path
        if name not in arrays:
            raise ValueError("Source lacks native state leaf: " + name)
        actual = arrays[name][frame]
        if expected.ndim and expected.shape[0] == 1:
            actual = actual[None]
        if actual.shape != expected.shape:
            raise ValueError("Native source state shape differs: " + name)
        if hasattr(value, "new_tensor"):
            return value.new_tensor(actual)
        return actual.astype(expected.dtype)
    return visit(template, []), mapping


def restore_state(native, arrays):
    state, mapping = state_tree(native.get_state_dict(), arrays)
    native.set_state_dict(state)
    # BaseEnv.set_state_dict restores physics only in pinned ManiSkill 3.0.1.
    native.agent.controller.reset()
    if state.get("controller"):
        native.agent.set_controller_state(state["controller"])
    actual = native.get_state_dict()
    max_error = 0.
    for field, path in mapping.items():
        leaf = actual
        for key in path:
            leaf = leaf[key]
        observed = array(leaf)
        if observed.ndim and observed.shape[0] == 1:
            observed = observed[0]
        error = float(np.max(np.abs(observed - arrays[field][0])))
        max_error = max(error, max_error)
        if error > 2e-5:
            raise ValueError("Native source state restoration differs: " + field)
    return {"leaf_paths": mapping, "max_abs_error": max_error,
            "controller": "reset then explicit set_controller_state when nonempty"}


def segments(task, arrays):
    command = arrays["command__environment_action"]
    count = len(command)
    if task == "PickCube-v1":
        close = int(np.flatnonzero(command[:, -1] < 0)[0])
        # Official close holds arm still; derive transport from actual source commands.
        moved = np.flatnonzero(np.linalg.norm(command[close:, :7] - command[close, :7], axis=1) > 1e-5)
        transport = close + int(moved[0]) if len(moved) else count
        if transport >= count:
            raise ValueError("Source has no transport segment")
        phase = np.where(np.arange(count) < close, 0, np.where(np.arange(count) < transport, 1, 2))
        return phase.astype(np.int32), [(0, close, "object_approach"), (close, transport, "object_grasp"), (transport, count, "goal_transport")]
    displacement = np.linalg.norm(arrays["state__actors_cube"][:, :2] - arrays["state__actors_cube"][0, :2], axis=1)
    moved = np.flatnonzero(displacement > .002)
    contact = max(8, int(moved[0]) - 1) if len(moved) else count // 2
    contact = min(count - 1, contact)
    return (np.arange(count) >= contact).astype(np.int32), [(0, contact, "object_approach"), (contact, count, "object_push")]


def offsets(seed, task):
    rng = np.random.default_rng(seed)
    obj = np.r_[rng.uniform(-.025, .025, 2), 0.]
    # Avoid a numerically identical scene; no object rotations are sampled by v1.
    if np.linalg.norm(obj) < .005:
        obj[0] = .01
    goal = obj.copy() if task == "PushCube-v1" else obj + np.r_[rng.uniform(-.01, .01, 2), 0.]
    return obj, goal


def retarget_positions(poses, phase, segment_list, object_offset, goal_offset):
    """Translation subgroup of SE(3), with continuous source-derived transitions."""
    targets = poses.copy()
    approach_end = segment_list[0][1]
    blend = np.clip(np.arange(len(poses)) / max(1, approach_end - 5), 0, 1)
    blend = blend * blend * (3 - 2 * blend)
    delta = blend[:, None] * object_offset
    if len(segment_list) == 3:
        start = segment_list[2][0]
        progress = np.clip((np.arange(len(poses)) - start) / max(1, len(poses) - start - 1), 0, 1)
        progress = progress * progress * (3 - 2 * progress)
        delta += progress[:, None] * (goal_offset - object_offset)
    targets[:, :3] += delta
    return targets


def lineage(spec, metadata):
    return {"source_dataset_id": spec["source"]["dataset_id"],
            "source_dataset_sha256": spec["source"]["manifest"]["sha256"],
            "source_episode_sha256": metadata["sha256"],
            "source_candidate_id": metadata["candidate_id"],
            "source_family_id": metadata["source_family_id"], "source_split": metadata["split"]}


def source_family(plan, metadata):
    """Resolve lineage only after checking every frozen source identity at publish."""
    provenance = metadata["provenance"]
    source = plan["source"]
    episode = next((item for item in source["manifest"]["episodes"]
                    if item["sha256"] == provenance.get("source_episode_sha256")), None)
    if (not episode or provenance.get("source_family_id") != episode["source_family_id"]
            or provenance.get("source_candidate_id") != episode["candidate_id"]
            or provenance.get("source_dataset_id") != source["dataset_id"]
            or provenance.get("source_dataset_sha256") != source["manifest"]["sha256"]
            or provenance.get("source_split") != plan["request"]["split"]
            or episode["split"] != plan["request"]["split"]):
        raise ValueError("Native augmented episode source identity differs from its frozen plan")
    return episode["source_family_id"]
