"""Freeze native task order and continuous per-seed RNG; no case replay."""
from ..evaluation_protocols import digest, get_protocol, verify_plan

DEFAULT_PROTOCOL = "robocasa-pretrain-default.v4"
PROTOCOL_IDS = {DEFAULT_PROTOCOL}
PROFILE = "robocasa-native-sequence.v1"
RETRY = "restart_all_selected_tasks_from_original_seed_with_fresh_policy"


def execution_contract(plan):
    verify_plan(plan)
    identifier = plan["protocol"]["id"]
    if identifier not in PROTOCOL_IDS:
        raise ValueError("The original RoboCasa evaluator requires a current pretrain plan")
    protocol = get_protocol(identifier)
    reference = {row["id"]: {**protocol["defaults"], **row,
                 "groups": {**protocol["defaults"].get("groups", {}), **row.get("groups", {})}}
                 for row in protocol["configurations"]}
    configurations = plan["configurations"]
    order = [row["id"] for row in protocol["configurations"] if row["id"] in {c["id"] for c in configurations}]
    if [row["id"] for row in configurations] != order:
        raise ValueError("Native task sequence must preserve the frozen official order")
    seeds = configurations[0]["eval_seeds"]
    for config in configurations:
        if config["eval_seeds"] != seeds or not 1 <= config["episodes"] <= 50:
            raise ValueError("Tasks require common seed streams and 1..50 native trials")
        for key, value in reference[config["id"]].items():
            if key not in {"episodes", "eval_seeds"} and config.get(key) != value:
                raise ValueError("Unsupported native condition change: " + key)
    streams = []
    for seed in seeds:
        case_ids, tasks = [], []
        for config in configurations:
            cases = [row for row in plan["cases"] if row["configuration_id"] == config["id"] and row["eval_seed"] == seed]
            if [row["scenario"]["slot_index"] for row in cases] != list(range(config["episodes"])):
                raise ValueError("Native trials must be a complete ordered reset sequence")
            if any(reason["code"] == "missing_dependency" for row in cases for reason in row["blockers"]):
                raise ValueError("Explicit native dependency blockers prevent execution")
            case_ids.extend(row["case_id"] for row in cases)
            tasks.append({"task_id": config["task_id"], "episodes": config["episodes"], "max_steps": config["max_steps"]})
        streams.append({"configuration_id": "selected-task-sequence", "eval_seed": seed,
                        "split": protocol["defaults"]["groups"]["split"], "tasks": tasks,
                        "requested_cases": len(case_ids), "native_cases": 50 * len(tasks),
                        "max_steps": max(row["max_steps"] for row in tasks), "case_ids": case_ids})
    result = {"schema": "robocasa-native-sequence-contract.v1", "protocol_id": identifier,
              "protocol_sha256": protocol["sha256"], "plan_sha256": plan["sha256"], "streams": streams,
              "retry_rule": RETRY, "official_score_available": False}
    return {**result, "sha256": digest(result)}
