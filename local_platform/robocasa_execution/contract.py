"""Frozen RoboCasa reference positions, distinct from realized native scenes."""
from copy import deepcopy

from ..evaluation_protocols import get_protocol, verify_plan, digest

PROFILES = ("robocasa-target50-pretrain.v2", "robocasa-target50-target.v2")
IO_PROFILE = "robocasa-pandaomron-pi05.v1"


def execution_contract(plan):
    """Validate every case and preserve the evaluator's ordered RNG streams.

    A slot is a reset position, never a synthetic seed or restored native state.
    The worker must publish the realized state separately before policy actions.
    This function grants neither model qualification nor execution admission.
    """
    verify_plan(plan)
    identifier = plan["protocol"]["id"]
    if identifier not in PROFILES:
        raise ValueError("RoboCasa native execution requires a current v2 protocol")
    protocol = get_protocol(identifier)
    if plan["protocol"]["sha256"] != protocol["sha256"]:
        raise ValueError("Frozen RoboCasa protocol is no longer current")
    reference = {item["id"]: dict(protocol["defaults"], **item)
                 for item in protocol["configurations"]}
    configurations = plan["configurations"]
    order = [item["id"] for item in protocol["configurations"]
             if item["id"] in {config["id"] for config in configurations}]
    if order != [item["id"] for item in configurations]:
        raise ValueError("Native task order must match the frozen official task set")
    seeds = configurations[0]["eval_seeds"]
    if not seeds or any(type(seed) is not int for seed in seeds):
        raise ValueError("An explicit evaluation seed is required")
    for config in configurations:
        expected = reference[config["id"]]
        for key in ("task_id", "robot_id", "controller", "max_steps", "warmup_steps",
                    "warmup_action", "control_frequency_hz"):
            if config.get(key) != expected.get(key):
                raise ValueError("Unsupported native condition change: " + key)
        if config["eval_seeds"] != seeds or not 1 <= config["episodes"] <= 50:
            raise ValueError("Configurations require common seed streams and 1..50 slots")
        if config["groups"]["split"] != protocol["defaults"]["groups"]["split"]:
            raise ValueError("Native object/layout split differs")
    cases = []
    for seed in seeds:
        for config in configurations:
            selected = [item for item in plan["cases"]
                        if item["configuration_id"] == config["id"] and item["eval_seed"] == seed]
            if [item["scenario"]["slot_index"] for item in selected] != list(range(config["episodes"])):
                raise ValueError("Native scene slots require an ordered, complete prefix")
            for item in selected:
                if item["scenario"]["resolution"] != "native_sequential_reset_position":
                    raise ValueError("Case has an incompatible scenario binding")
                if any(blocker["code"] == "missing_dependency" for blocker in item["blockers"]):
                    raise ValueError("Explicit missing dependencies prevent native execution")
                case = {key: deepcopy(item[key]) for key in
                        ("case_id", "configuration_id", "task_id", "eval_seed", "episode_index", "scenario")}
                case["max_steps"] = config["max_steps"]
                cases.append(case)
    if len(cases) != len(plan["cases"]):
        raise ValueError("Native order omitted or duplicated frozen cases")
    result = {"schema": "robocasa-reference-streams.v1", "protocol_id": identifier,
              "protocol_sha256": protocol["sha256"], "plan_sha256": plan["sha256"],
              "split": protocol["defaults"]["groups"]["split"], "profile": IO_PROFILE,
              "task_order": order, "eval_seeds": deepcopy(seeds), "cases": cases,
              "requested_cases": len(cases), "official_cases_per_task": 50,
              "order": "seed_then_official_task_then_native_reset_slot",
              "numpy_seed_scope": "once_before_first_task_per_seed",
              "model_rng_scope": "one_fresh_key_0_stream_per_seed_across_tasks_and_episodes",
              "discarded_constructor_resets_per_task": 1,
              "reset_prefix_replay_without_actions_verified": False,
              "reference_pipeline_conformance": "NOT_VERIFIED", "official_score_available": False}
    result["sha256"] = digest(result)
    return result
