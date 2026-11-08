"""Preserve native episode IDs and one continuous Octo RNG per invocation."""
from ..evaluation_protocols import digest, get_protocol, verify_plan
from .native import CHECKPOINTS, TABLE_TASKS, SINK_TASK

PROTOCOL_ID = "simpler-octo-bridge.v1"


def execution_contract(plan):
    verify_plan(plan)
    if plan["protocol"]["id"] != PROTOCOL_ID:
        raise ValueError("A fixed Simpler Octo Bridge protocol is required")
    protocol = get_protocol(PROTOCOL_ID)
    reference = {item["id"]: {**protocol["defaults"], **item} for item in protocol["configurations"]}
    streams = []
    for config in plan["configurations"]:
        for key, value in reference[config["id"]].items():
            if key not in {"episodes", "eval_seeds"} and config.get(key) != value:
                raise ValueError("Fixed native configuration changed: " + key)
        for seed in config["eval_seeds"]:
            cases = [case for case in plan["cases"] if case["configuration_id"] == config["id"]
                     and case["eval_seed"] == seed]
            if ([case["scenario"].get("native_episode_id") for case in cases] != list(range(config["episodes"]))
                    or any(case["policy_seed"] != seed for case in cases)):
                raise ValueError("Native episode prefix or policy RNG scope changed")
            if any(reason["code"] == "missing_dependency" for case in cases for reason in case["blockers"]):
                raise ValueError("Explicit dependency blockers prevent execution")
            streams.append({"configuration_id": config["id"], "task_id": config["task_id"],
                "checkpoint_id": config["checkpoint_id"], "checkpoint_sha256": config["checkpoint_sha256"],
                "eval_seed": seed, "requested_cases": len(cases), "max_steps": config["max_steps"],
                "native_episode_ids": [case["scenario"]["native_episode_id"] for case in cases],
                "case_ids": [case["case_id"] for case in cases]})
    streams.sort(key=lambda row: (row["task_id"] == SINK_TASK, row["eval_seed"],
        CHECKPOINTS.index(row["checkpoint_id"]), (*TABLE_TASKS, SINK_TASK).index(row["task_id"])))
    if sum(row["requested_cases"] for row in streams) != len(plan["cases"]):
        raise ValueError("Native streams differ from the frozen case set")
    value = {"schema_version": "simpler-octo-execution-contract.v1", "protocol_id": PROTOCOL_ID,
        "protocol_sha256": protocol["sha256"], "plan_sha256": plan["sha256"], "streams": streams,
        "retry_rule": "restart_invocation_from_episode_zero_with_fresh_native_policy",
        "seed_rule": "policy_rng_once_per_invocation_never_an_environment_reset_seed",
        "official_score_available": False}
    return {**value, "sha256": digest(value)}
