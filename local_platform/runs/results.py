"""Validate worker results and recompute evaluation summaries."""
from __future__ import annotations

import math
from .codec import encode
from .models import WorkerResult
from . import bindings


def validate_worker_result(result: dict, spec: dict, binding: dict) -> None:
    checked = WorkerResult.model_validate(result)
    provenance = checked.provenance
    for name in ("benchmark", "task", "backend", "policy"):
        if getattr(provenance, name) != spec[name + "_id"]:
            raise RuntimeError(f"结果来源 {name} 与冻结计划不一致")
    if provenance.seed != spec["seed"]:
        raise RuntimeError("结果随机种子与冻结计划不一致")
    if provenance.executable != binding["python"] or provenance.python != binding["python_version"]:
        raise RuntimeError("结果解释器身份与冻结运行时不一致")
    if binding.get("task_manifest_sha256") and result["provenance"].get("task_manifest_sha256") != binding["task_manifest_sha256"]:
        raise RuntimeError("结果任务清单身份与冻结计划不一致")
    evaluation = spec.get("purpose") == "model_evaluation"
    if result["validation_kind"] != ("model_evaluation" if evaluation else "environment_smoke_test"):
        raise RuntimeError("结果用途与冻结计划不一致")
    if result["provenance"]["is_mock"] is not False or result["provenance"]["eligible_for_comparison"] is not evaluation:
        raise RuntimeError("结果的 Mock 或模型评分标记与用途不一致")
    if evaluation:
        fixed = binding.get("policy", {})
        for key in ("model_id", "model_manifest_sha256", "weights_sha256", "protocol_sha256"):
            if result["provenance"].get(key) != fixed.get(key) or not fixed.get(key):
                raise RuntimeError(f"模型评测结果身份 {key} 与冻结配对不一致")
        if result["provenance"].get("policy_epoch") != spec.get("_policy_epoch"):
            raise RuntimeError("模型评测结果策略 epoch 不一致")
    for package in bindings.result_packages(spec):
        if not provenance.versions.get(package) or provenance.versions[package] != binding["versions"].get(package):
            raise RuntimeError(f"结果核心包 {package} 与冻结版本不一致")
    for package, version in provenance.versions.items():
        if version is not None and binding["versions"].get(package) != version:
            raise RuntimeError(f"结果包 {package} 不属于冻结运行时")
    if len(checked.episodes) != spec["episodes"]:
        raise RuntimeError("已完成 episode 数与冻结计划不一致")
    for index, episode in enumerate(checked.episodes):
        if episode.episode != index + 1 or episode.steps > spec["max_steps"]:
            raise RuntimeError("结果 episode 索引或步数与冻结计划不一致")
        if not evaluation and episode.steps < 1:
            raise RuntimeError("环境检查必须执行至少一步")
        if episode.seed is not None and episode.seed != spec["seed"] + index:
            raise RuntimeError("结果 episode 随机种子与冻结计划不一致")
        if not math.isfinite(episode.reward):
            raise RuntimeError("结果包含非有限 reward")
    if evaluation:
        validate_evaluation_score(result, spec, binding)
    encode(result)  # Reject nonfinite values in summary, trajectory and extra details.


def validate_evaluation_score(result: dict, spec: dict, binding: dict) -> None:
    """Accept only a complete, internally consistent fixed-protocol case set."""
    if binding.get("policy", {}).get("integration_plan"):
        from local_platform.evaluation.results import validate_integrated_score
        validate_integrated_score(result, spec, binding)
        validate_score_summary(result)
        return
    if spec["benchmark_id"] == "libero":
        from local_platform.vla.scoring import validate_cases
        validate_cases(result, spec, binding)
        validate_score_summary(result)
        return
    raise RuntimeError("不支持的旧评测协议；请使用当前三算法的固定评测计划")


def validate_score_summary(result):
    episodes = result["episodes"]
    expected = {"episodes": len(episodes), "completed_episodes": len(episodes),
                "mean_reward": sum(e["reward"] for e in episodes) / len(episodes),
                "mean_steps": sum(e["steps"] for e in episodes) / len(episodes),
                "total_steps": sum(e["steps"] for e in episodes),
                "success_rate": sum(e["success"] for e in episodes) / len(episodes)}
    for key, value in expected.items():
        actual = result["summary"].get(key)
        if isinstance(actual, bool) or not isinstance(actual, (int, float)) or not math.isclose(actual, value, rel_tol=1e-12, abs_tol=1e-12):
            raise RuntimeError(f"评测汇总 {key} 与逐回合重算值不一致")
    duration = result["summary"].get("duration_seconds")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration < 0:
        raise RuntimeError("评测时长无效")
