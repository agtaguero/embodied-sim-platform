from ..evaluation_protocols import digest, get_protocol, verify_plan

PROTOCOL_ID = "robotwin-serial-native.v4"
PROFILE = "robotwin-serial-native.v1"
RETRY = "restart_whole_configuration_from_original_seed_with_fresh_policy"


def execution_contract(plan):
    verify_plan(plan)
    if plan["protocol"]["id"] != PROTOCOL_ID:
        raise ValueError("A fixed RoboTwin native serial v4 plan is required")
    protocol = get_protocol(PROTOCOL_ID)
    reference = {row["id"]: {**protocol["defaults"], **row} for row in protocol["configurations"]}
    streams = []
    for config in plan["configurations"]:
        for key, value in reference[config["id"]].items():
            if key not in {"episodes", "eval_seeds"} and config.get(key) != value:
                raise ValueError("Fixed native RoboTwin configuration changed: " + key)
        if not 1 <= config["episodes"] <= 100:
            raise ValueError("Native test_num must be in [1,100]")
        for seed in config["eval_seeds"]:
            cases = [row for row in plan["cases"] if row["configuration_id"] == config["id"]
                     and row["eval_seed"] == seed]
            if [row["scenario"]["slot_index"] for row in cases] != list(range(config["episodes"])):
                raise ValueError("Requested native episode indexes differ from the fixed plan")
            if any(reason["code"] == "missing_dependency" for row in cases for reason in row["blockers"]):
                raise ValueError("Explicit dependency blockers prevent execution")
            streams.append({"configuration_id": config["id"], "task_id": config["task_id"],
                            "difficulty": config["groups"]["difficulty"], "eval_seed": seed,
                            "requested_cases": len(cases), "native_cases": 100,
                            "instruction_generator_test_num": len(cases), "max_steps": config["max_steps"],
                            "case_ids": [row["case_id"] for row in cases]})
    result = {"schema_version": "robotwin-serial-contract.v1", "protocol_id": PROTOCOL_ID,
              "protocol_sha256": protocol["sha256"], "plan_sha256": plan["sha256"],
              "streams": streams, "retry_rule": RETRY, "official_score_available": False}
    return {**result, "sha256": digest(result)}
