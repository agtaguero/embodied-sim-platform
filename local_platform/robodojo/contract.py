"""Bind reference plans to unchanged configuration/seed native invocations."""
from ..evaluation_protocols import get_protocol, verify_plan
from .contracts import DEFAULT_PROTOCOL, PROTOCOL_ID, integer, sealed, task_record

MODEL_IDS = {seed: f"robodojo-pi05-seed{seed}" for seed in range(3)}
PROFILE = "robodojo-arx-x5-joint14-pi05.v1"


def execution_contract(plan):
    verify_plan(plan)
    protocol_id = plan["protocol"]["id"]
    protocol = get_protocol(protocol_id)
    if protocol_id not in (PROTOCOL_ID, DEFAULT_PROTOCOL) or plan["protocol"]["sha256"] != protocol["sha256"]:
        raise ValueError("A current fixed RoboDojo protocol is required")
    changes = plan["request"]["overrides"]
    if set(changes) - {"episodes", "eval_seeds"}:
        raise ValueError("Native execution only permits task/seed selection and a reduced episode budget")
    reference = {item["id"]: {**protocol["defaults"], **item} for item in protocol["configurations"]}
    streams = []
    for config in plan["configurations"]:
        task = task_record(config["id"])
        expected = reference[config["id"]]
        for key, value in expected.items():
            if key not in {"episodes", "eval_seeds"} and config.get(key) != value:
                raise ValueError("Native configuration changed: " + key)
        episodes = integer(config["episodes"], "episodes", 1, task["episodes_per_seed"])
        seeds = config["eval_seeds"]
        if not seeds or len(set(seeds)) != len(seeds):
            raise ValueError("Choose distinct checkpoint/evaluation seeds")
        for seed in seeds:
            integer(seed, "checkpoint/evaluation seed", 0, 2)
            cases = [item for item in plan["cases"]
                     if item["configuration_id"] == config["id"] and item["eval_seed"] == seed]
            if [item["episode_index"] for item in cases] != list(range(episodes)):
                raise ValueError("Native cases must preserve their complete ordered prefix")
            if any(reason["code"] == "missing_dependency" for item in cases for reason in item["blockers"]):
                raise ValueError("Explicit dependency blockers prevent execution")
            streams.append({"configuration_id": config["id"], "task_id": config["task_id"], "eval_seed": seed,
                            **({"dimension": config["groups"]["dimension"], "policy_seed": seed} if protocol_id == DEFAULT_PROTOCOL else {"model_id": MODEL_IDS[seed]}),
                            "requested_cases": episodes, "native_cases": task["episodes_per_seed"],
                            "max_steps": task["native_step_limit"], "case_ids": [item["case_id"] for item in cases],
                            "budget_kind": "native" if episodes == task["episodes_per_seed"] else "custom"})
    if sum(item["requested_cases"] for item in streams) != len(plan["cases"]):
        raise ValueError("Invocation set differs from frozen cases")
    return sealed({"schema_version": "robodojo-execution-contract.v2", "protocol_id": protocol_id,
                   "protocol_sha256": protocol["sha256"], "plan_sha256": plan["sha256"], "profile": PROFILE,
                   "streams": streams, "model_rng_scope": "one_process_per_configuration_and_seed",
                   "retry_rule": "restart_configuration_from_first_case_with_fresh_policy",
                   "official_score_available": False})
