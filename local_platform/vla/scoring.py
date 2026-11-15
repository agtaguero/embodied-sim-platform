"""Validate a native LIBERO case set before publishing comparable metrics."""
from .artifacts import digest
from local_platform.integration.native_profile import protocol


def validate_cases(result, spec, binding):
    fixed = binding["policy"]
    expected = protocol(spec["task_id"], spec.get("init_state_index", 0), spec["episodes"])
    if fixed.get("protocol") != expected or fixed.get("protocol_sha256") != digest(expected):
        raise RuntimeError("LIBERO 评测协议与冻结案例不一致")
    if any(spec.get(key) != expected[key] for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed")):
        raise RuntimeError("LIBERO 评测配置与协议不一致")
    provenance = result["provenance"]
    if (provenance.get("evaluation_protocol") != expected or provenance.get("inference_mode") != "REMOTE_GRPC"
            or provenance.get("policy_process_separation") is not True or provenance.get("case_coverage") != 1.0):
        raise RuntimeError("LIBERO 评测缺少协议、独立策略进程或完整案例覆盖证据")
    errors = 0
    for index, episode in enumerate(result["episodes"]):
        initial = expected["initial_state_indices"][index]
        seed = expected["seed"] + index
        if (episode.get("seed") != seed or episode.get("init_state_index") != initial
                or episode.get("case_id") != f"case-{spec['task_id']}-init-{initial}-seed-{seed}"):
            raise RuntimeError("LIBERO 原生案例初态、种子或身份不一致")
        steps, outcome = episode["steps"], episode.get("outcome")
        if type(episode.get("native_success")) is not bool or episode["success"] != episode["native_success"]:
            raise RuntimeError("LIBERO 成功标签必须来自原生 BDDL 判定")
        if outcome == "SUCCESS":
            valid = (episode["success"] is True and episode["terminated"] is True
                     and episode["truncated"] is False and episode.get("policy_error") is None
                     and (steps > 0 or episode.get("success_after_warmup") is True))
        elif outcome == "TASK_FAILURE":
            valid = (episode["success"] is False and steps > 0 and episode.get("policy_error") is None
                     and (episode["terminated"] is True and episode["truncated"] is False
                          or steps == expected["max_steps"] and episode["terminated"] is False and episode["truncated"] is True))
        elif outcome == "POLICY_ERROR":
            errors += 1
            valid = (episode["success"] is False and steps < expected["max_steps"]
                     and episode["terminated"] is False and episode["truncated"] is False
                     and isinstance(episode.get("policy_error"), str) and bool(episode["policy_error"]))
        else:
            valid = False
        # Native LIBERO's default sparse reward is 1 only on a successful step.
        expected_reward = 1.0 if outcome == "SUCCESS" and steps > 0 else 0.0
        if not valid or episode["reward"] != expected_reward:
            raise RuntimeError("LIBERO 成功、终止、步数或原生稀疏奖励互相矛盾")
    if provenance.get("policy_error_cases") != errors:
        raise RuntimeError("LIBERO 策略错误计数不一致")
