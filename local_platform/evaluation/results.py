"""Validation of complete model evaluations under a frozen integration plan."""
from __future__ import annotations

import math
import re
import hashlib
import json

from local_platform.native.serde import digest
from local_platform.evaluation.limits import MAX_ACTION_TRACE_BYTES


def _rpc_episode_id(case_id):
    return "case-" + hashlib.sha256(case_id.encode("utf-8")).hexdigest()


def _trace_schema(plan):
    from local_platform.integration.bindings import SCHEMA_VERSION
    from local_platform.integration.external_bindings import PHYSICAL_SCHEMA_VERSION
    return "model-executed-actions.v3" if plan["schema_version"] in {SCHEMA_VERSION, PHYSICAL_SCHEMA_VERSION} else "model-executed-actions.v2"


def validate_integrated_score(result, spec, binding):
    fixed = binding["policy"]
    plan, protocol = fixed["integration_plan"], fixed["protocol"]
    from local_platform.integration import verify_binding
    verify_binding(plan)
    semantic = _trace_schema(plan) == "model-executed-actions.v3"
    if fixed.get("protocol_sha256") != digest(protocol):
        raise RuntimeError("评测协议摘要不一致")
    if (protocol.get("integration_plan_sha256") != plan["sha256"]
            or protocol.get("io_profile_id") != plan["input_profile"]
            or protocol.get("output_profile_id") != plan["output_profile"]
            or protocol.get("timing_mode") != plan["timing_mode"]):
        raise RuntimeError("评测协议的观测动作或时序与冻结绑定不一致")
    for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed"):
        if spec.get(key) != protocol.get(key):
            raise RuntimeError(f"评测配置 {key} 与冻结协议不一致")
    provenance = result["provenance"]
    if (provenance.get("evaluation_protocol") != protocol
            or provenance.get("integration_plan_sha256") != plan["sha256"]
            or provenance.get("inference_mode") != "REMOTE_GRPC"
            or provenance.get("policy_process_separation") is not True
            or provenance.get("case_coverage") != 1.0):
        raise RuntimeError("评测适配、协议、进程分离或案例覆盖证据无效")
    episodes = result["episodes"]
    if len(episodes) != protocol["episodes"]:
        raise RuntimeError("评测案例数与冻结协议不一致")
    case_ids = set()
    errors = 0
    for index, episode in enumerate(episodes):
        seed = protocol["seed"] + index
        expected_case = f"{spec['benchmark_id']}:{spec['task_id']}:episode-{index + 1}:seed-{seed}"
        if spec["benchmark_id"] == "libero":
            init_index = protocol["initial_state_indices"][index]
            expected_case += f":init-{init_index}"
            if episode.get("init_state_index") != init_index:
                raise RuntimeError("LIBERO 初态与冻结案例不一致")
        if (episode.get("case_id") != expected_case or expected_case in case_ids
                or episode.get("seed") != seed or episode.get("episode") != index + 1):
            raise RuntimeError("评测案例身份不一致或重复")
        case_ids.add(expected_case)
        if semantic and episode.get("rpc_episode_id") != _rpc_episode_id(expected_case):
            raise RuntimeError("评测 RPC 回合身份与完整案例身份不一致")
        success, outcome = episode.get("success"), episode.get("outcome")
        if (type(success) is not bool or type(episode.get("native_success")) is not bool
                or outcome != "POLICY_ERROR" and episode["native_success"] is not success):
            raise RuntimeError("缺少一致的原生成功条件")
        error = episode.get("policy_error")
        steps = episode["steps"]
        if type(steps) is not int or not 0 <= steps <= protocol["max_steps"]:
            raise RuntimeError("实际执行步数超出评测协议")
        if outcome == "SUCCESS":
            valid = success and not error
        elif outcome == "TASK_FAILURE":
            valid = (not success and not error and (episode["terminated"] or episode["truncated"]))
        elif outcome == "POLICY_ERROR":
            errors += 1
            valid = not success and isinstance(error, str) and bool(error)
        else:
            valid = False
        if not valid:
            raise RuntimeError("评测成功条件与回合结果不一致")
        duration = episode.get("simulation_duration_seconds")
        if (isinstance(duration, bool) or not isinstance(duration, (int, float))
                or not math.isfinite(duration) or duration < 0 or steps > 0 and duration <= 0):
            raise RuntimeError("评测缺少真实物理推进时间")
    if provenance.get("policy_error_cases") != errors:
        raise RuntimeError("策略错误案例计数不一致")
    trace = provenance.get("action_trace", {})
    if (trace.get("file") != "policy-actions.jsonl" or trace.get("schema") != _trace_schema(plan)
            or trace.get("row_count") != sum(item["steps"] for item in episodes)
            or type(trace.get("size_bytes")) is not int or not 0 <= trace["size_bytes"] <= MAX_ACTION_TRACE_BYTES
            or not re.fullmatch(r"[0-9a-f]{64}", trace.get("sha256", ""))):
        raise RuntimeError("已执行动作记录不完整")


def verify_integrated_trace(path, result):
    """Check the persisted native-action evidence before accepting a score."""
    trace = result["provenance"]["action_trace"]
    schema = trace.get("schema")
    if schema not in {"model-executed-actions.v2", "model-executed-actions.v3"}:
        raise RuntimeError("未知动作记录协议")
    semantic = schema == "model-executed-actions.v3"
    plan = result["provenance"].get("integration_plan")
    if semantic:
        from local_platform.integration.bindings import validate_binding
        from local_platform.integration.schema import validate_action, jsonable
        try:
            validate_binding(plan, require_current=True)
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError("语义动作记录缺少冻结绑定") from exc
        if plan["sha256"] != result["provenance"].get("integration_plan_sha256"):
            raise RuntimeError("语义动作记录绑定摘要不一致")
    if path.is_symlink() or not path.is_file() or path.stat().st_size != trace["size_bytes"]:
        raise RuntimeError("动作记录文件缺失或大小不一致")
    checksum, size, rows = hashlib.sha256(), 0, 0
    with path.open("rb") as stream:
        for episode in result["episodes"]:
            elapsed = 0.
            last_chunk, last_physics = None, 0
            native_success = bool(episode.get("success_after_warmup", False))
            final_success = native_success
            for step in range(1, episode["steps"] + 1):
                line = stream.readline(1024**2 + 1)
                size += len(line)
                if not line or len(line) > 1024**2 or size > MAX_ACTION_TRACE_BYTES:
                    raise RuntimeError("动作记录缺行或超过大小限制")
                checksum.update(line)
                row = json.loads(line)
                if (row.get("episode") != episode["episode"] or row.get("case_id") != episode["case_id"]
                        or row.get("step") != step or row.get("inference_seq") != step):
                    raise RuntimeError("动作记录案例、顺序与回合不一致")
                for key in (("action",) if semantic else ("action", "source_action")):
                    values = row.get(key)
                    if (not isinstance(values, list) or not values
                            or key == "source_action" and len(values) != 7
                            or any(type(x) not in (int, float) or not math.isfinite(x) for x in values)):
                        raise RuntimeError("动作记录含无效命令")
                if semantic:
                    try:
                        action = validate_action(row.get("semantic_action"))
                    except (ValueError, KeyError, TypeError) as exc:
                        raise RuntimeError("动作记录含无效语义命令") from exc
                    groups = {group["name"]: group for group in action["groups"]}
                    arm, gripper = groups.get("arm", {}), groups.get("gripper", {})
                    if (set(groups) != {"arm", "gripper"} or arm.get("kind") != "ee_delta_pose"
                            or gripper.get("kind") != "gripper_direction"
                            or arm.get("frame") != plan["target"]["frame"]
                            or arm.get("reference_point") != plan["target"]["reference_point"]
                            or arm.get("reference") != "measured"):
                        raise RuntimeError("语义动作与冻结控制器映射不一致")
                    if action["sample_period_s"] != 1. / plan["source_control_frequency_hz"]:
                        raise RuntimeError("语义动作采样周期与冻结映射不一致")
                    source = action.get("source")
                    if source is not None and row.get("source_action") != jsonable(source["values"]):
                        raise RuntimeError("动作记录的源输出诊断不一致")
                    if source is None and "source_action" in row:
                        raise RuntimeError("动作记录含无来源的检查点输出")
                    if (row.get("rpc_episode_id") != _rpc_episode_id(episode["case_id"])
                            or row["rpc_episode_id"] != episode.get("rpc_episode_id")
                            or not isinstance(row.get("conversion_diagnostics"), dict)
                            or not re.fullmatch(r"[0-9a-f]{64}", row.get("observation_payload_sha256", ""))):
                        raise RuntimeError("动作记录缺少有效身份或转换诊断")
                    horizon = plan["execution_horizon"]
                    chunk_id, offset = row.get("chunk_id"), row.get("chunk_offset")
                    if (row.get("execution_horizon") != horizon
                            or row.get("prediction_horizon") != plan["prediction_horizon"]
                            or not isinstance(chunk_id, str) or not chunk_id or len(chunk_id.encode()) > 128
                            or type(offset) is not int or offset != (step - 1) % horizon
                            or last_chunk is not None and ((offset > 0) != (chunk_id == last_chunk))):
                        raise RuntimeError("动作记录的预测块消费顺序无效")
                    if action.get("source_observation_seq") != step - offset:
                        raise RuntimeError("语义动作的源观测序号与预测块不一致")
                    last_chunk = chunk_id
                    compute = row.get("prediction_compute_ns")
                    if type(compute) is not int or compute < 0:
                        raise RuntimeError("动作记录的推理计算时间无效")
                    physical = row.get("physics_steps")
                    if physical is not None:
                        if type(physical) is not int or physical <= last_physics:
                            raise RuntimeError("动作记录的物理步数没有推进")
                        last_physics = physical
                    if any(type(row.get(key)) is not bool for key in ("native_success", "native_done", "native_truncated")):
                        raise RuntimeError("动作记录缺少原生成功和终止证据")
                    final_success = row["native_success"]
                    native_success = native_success or final_success
                current = row.get("simulation_time_seconds")
                if type(current) not in (int, float) or not math.isfinite(current) or current <= elapsed:
                    raise RuntimeError("动作记录没有真实推进的仿真时间")
                elapsed = current
                rows += 1
            if not math.isclose(elapsed, episode["simulation_duration_seconds"], rel_tol=1e-8, abs_tol=1e-8):
                raise RuntimeError("动作记录与回合的仿真时间不一致")
            if semantic and (episode.get("native_success") is not native_success
                             or episode.get("success_at_end") is not final_success):
                raise RuntimeError("动作记录与回合的原生成功证据不一致")
        if stream.read(1) or checksum.hexdigest() != trace["sha256"] or rows != trace["row_count"]:
            raise RuntimeError("动作记录摘要或覆盖数量不一致")
