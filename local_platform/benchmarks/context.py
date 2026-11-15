"""Versioned checkpoint declarations, separate from inference or score qualification.

Only dedicated, fixed-checkpoint registries call this module. These declarations
are not evidence that training was reproduced. Frozen v1 declarations must remain
stable; changed declarations require a new schema, never rewriting old executions.
"""
from copy import deepcopy

from local_platform.evaluation_protocols import digest


def training_provenance(benchmark):
    if benchmark == "robotwin":
        checkpoint = {
            "repository": "https://huggingface.co/datasets/TianxingChen/RoboTwin2.0",
            "revision": "a967b852afa21a9cbf19a198f7e653109042e87c",
            "path": "cotrain_ckpt/Pi_05/RoboTwin-lerobot_v30-aloha_agilex-joint-0.tar.gz",
        }
        track, source = "cotrain_unspecified", "official_public_cotrain_checkpoint"
    elif benchmark == "robocasa":
        checkpoint = {
            "repository": "https://huggingface.co/robocasa/robocasa365_checkpoints",
            "revision": "c484448aba1a9b60a04c9b0ca117241518ea69f3",
            "path": "pi05_pretrain_human300/multitask_learning/75000",
        }
        track, source = "multitask_pretraining", "official_public_multitask_pretrain_checkpoint"
    else:
        raise ValueError("Unknown fixed-checkpoint benchmark")
    return {"schema": "native-training-provenance.v1", "scope": "registry_checkpoint_declaration",
            "checkpoint": checkpoint, "source": source, "track": track,
            "status": "checkpoint_declared_training_not_independently_verified",
            "task_group": None, "data_fraction": None, "local_finetuning": False}


def benchmark_context(plan, model_binding):
    protocol = plan["protocol"]["id"]
    if protocol == "robotwin-easy-hard.v2":
        benchmark, axis, role = "robotwin", "difficulty", "cotrain_evaluation"
    elif protocol in {"robocasa-target50-pretrain.v2", "robocasa-target50-target.v2"}:
        benchmark, axis = "robocasa", "split"
        role = "multitask_evaluation" if protocol.endswith("pretrain.v2") else "pretraining_only_transfer"
    else:
        raise ValueError("No training declaration for this native protocol")
    provenance = training_provenance(benchmark)
    reasons = ["参考评测流水线尚未验证等价，不能标记为官方成绩"]
    if benchmark == "robotwin":
        reasons.append("公开 checkpoint 为 cotrain；训练任务组成、训练规模和数据比例尚未核实")
    else:
        reasons.append("已确认公开 multitask pretrain checkpoint 身份；训练过程未由平台独立核实")
        if role == "pretraining_only_transfer":
            reasons.append("此 checkpoint 未声明 target 微调资格；当前作为预训练模型迁移评测，不能对应 target 微调成绩")
    value = {
        "schema": "native-benchmark-context.v1", "benchmark_id": benchmark, "protocol_id": protocol,
        "model_id": model_binding["model_id"], "model_identity_sha256": model_binding["identity_sha256"],
        "checkpoint": provenance["checkpoint"],
        "training": {key: provenance[key] for key in ("track", "status", "task_group", "data_fraction")},
        "evaluation": {"splits": sorted({c["groups"][axis] for c in plan["configurations"]}), "role": role},
        "comparability": {"official_score_available": False, "reference_pipeline_conformance": "NOT_VERIFIED",
                          "official_track_qualified": False, "reasons": reasons},
    }
    value["sha256"] = digest(value)
    return value


def frozen_context(execution, plan):
    """Old histories have no declaration; never infer one using today's registry."""
    if "benchmark_context" not in execution:
        return None
    value = execution["benchmark_context"]
    if value != benchmark_context(plan, execution["model_binding"]):
        raise ValueError("Frozen benchmark training/comparability declaration differs")
    return deepcopy(value)


def comparison_context(value):
    """Model/checkpoint identities are compared as models, not rollout conditions."""
    return {key: deepcopy(value[key]) for key in
            ("schema", "benchmark_id", "protocol_id", "training", "evaluation", "comparability")}
