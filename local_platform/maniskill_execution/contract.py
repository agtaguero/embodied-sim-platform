"""Freeze each task or reference checkpoint as one ordered native RNG stream."""
from ..evaluation_protocols import digest, get_protocol, verify_plan

VISUAL_PROTOCOL = "maniskill-visual-default.v1"
PROTOCOL_IDS = {VISUAL_PROTOCOL, "maniskill-ppo-readme-example.v1", "maniskill-ppo-checkpoints.v1"}
PROFILE = "maniskill-ppo-state.v1"


def execution_contract(plan):
    verify_plan(plan)
    protocol_id = plan["protocol"]["id"]
    if protocol_id not in PROTOCOL_IDS:
        raise ValueError("A versioned ManiSkill execution protocol is required")
    protocol = get_protocol(protocol_id)
    if set(plan["request"]["overrides"]) - {"episodes", "eval_seeds"}:
        raise ValueError("ManiSkill only permits stream selection, episode budget and evaluation seed")
    visual = protocol_id == VISUAL_PROTOCOL
    reference = {c["id"]: {**protocol["defaults"], **c} for c in protocol["configurations"]}
    streams = []
    for config in plan["configurations"]:
        expected = reference[config["id"]]
        for key, value in expected.items():
            if key not in {"episodes", "eval_seeds"} and config.get(key) != value:
                raise ValueError("Native checkpoint configuration changed: " + key)
        if not 1 <= config["episodes"] <= 1000:
            raise ValueError("Native invocation supports one to 1000 complete episodes")
        if visual and len(config["eval_seeds"]) != 1:
            raise ValueError("Visual tasks use one continuous seed stream per task")
        for seed in config["eval_seeds"]:
            cases = [case for case in plan["cases"] if case["configuration_id"] == config["id"]
                     and case["eval_seed"] == seed]
            if [case["episode_index"] for case in cases] != list(range(config["episodes"])):
                raise ValueError("Native cases must preserve a complete ordered prefix")
            if any(reason["code"] == "missing_dependency" for case in cases for reason in case["blockers"]):
                raise ValueError("Explicit dependency blockers prevent execution")
            binding = ({key: config[key] for key in ("robot_id", "controller", "instruction", "action_dimension",
                                                    "control_frequency_hz", "environment_seed")} if visual else
                       {key: config[key] for key in ("checkpoint_id", "checkpoint_sha256")})
            streams.append({"configuration_id": config["id"], **binding, "task_id": config["task_id"],
                            "eval_seed": seed, "requested_cases": len(cases), "max_steps": config["max_steps"],
                            "num_eval_steps": len(cases) * config["max_steps"],
                            "case_ids": [case["case_id"] for case in cases]})
    if sum(stream["requested_cases"] for stream in streams) != len(plan["cases"]):
        raise ValueError("Native invocation set differs from frozen cases")
    value = {"schema_version": "maniskill-execution-contract.v1", "profile": "maniskill-visual.v1" if visual else PROFILE,
             "protocol_id": protocol_id, "protocol_sha256": protocol["sha256"],
             "plan_sha256": plan["sha256"], "streams": streams,
             "retry_rule": "restart_binding_from_first_case_with_fresh_native_process",
             "rng_scope": "native_process_per_task_and_seed" if visual else "native_process_per_checkpoint_configuration_and_seed",
             "official_score_available": False}
    return {**value, "sha256": digest(value)}
