"""Deterministic expansion that retains every requested case, including blockers."""
from __future__ import annotations

import copy

from .catalog import ProtocolError, digest, get_protocol

MAX_CASES = 100_000
_OVERRIDES = {"episodes", "eval_seeds", "max_steps", "max_time_seconds", "warmup_steps",
              "robot_id", "controller", "initial_state_indices"}


def _integer(value, label, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ProtocolError(f"{label} must be an integer in [{minimum}, {maximum}]")
    return value


def _unique(values, label, validator):
    if not isinstance(values, list) or not values:
        raise ProtocolError(f"{label} must be a nonempty list")
    checked = [validator(value) for value in values]
    if len(set(checked)) != len(checked):
        raise ProtocolError(f"{label} cannot contain duplicates")
    return checked


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 240:
        raise ProtocolError("Expected a nonempty identifier of at most 240 characters")
    return value


def _configurations(protocol):
    result = []
    for item in protocol["configurations"]:
        resolved = dict(copy.deepcopy(protocol["defaults"]), **copy.deepcopy(item))
        resolved["groups"] = dict(protocol["defaults"].get("groups", {}), **item.get("groups", {}))
        result.append(resolved)
    return result


def _select(configs, task_ids, configuration_ids, groups):
    known_tasks = {item["task_id"] for item in configs}
    known_configs = {item["id"] for item in configs}
    tasks = None if task_ids is None else set(_unique(task_ids, "task_ids", _text))
    ids = None if configuration_ids is None else set(_unique(configuration_ids, "configuration_ids", _text))
    if tasks is not None and tasks - known_tasks:
        raise ProtocolError("Unknown task in this versioned protocol")
    if ids is not None and ids - known_configs:
        raise ProtocolError("Unknown configuration in this versioned protocol")
    filters = {}
    if groups is not None:
        if not isinstance(groups, dict):
            raise ProtocolError("groups must be an object of group name to selected values")
        for key, values in groups.items():
            known = {item["groups"][key] for item in configs if key in item["groups"]}
            if not known:
                raise ProtocolError("Unknown protocol group")
            selected = set(_unique(values, "group values", _text))
            if selected - known:
                raise ProtocolError("Unknown protocol group value")
            filters[key] = selected
    selected = [item for item in configs if (tasks is None or item["task_id"] in tasks)
                and (ids is None or item["id"] in ids)
                and all(item["groups"].get(key) in values for key, values in filters.items())]
    if not selected:
        raise ProtocolError("Selection contains no configurations")
    # Explicit selections cannot be silently erased by a conflicting filter.
    if tasks is not None and tasks - {item["task_id"] for item in selected}:
        raise ProtocolError("Requested task conflicts with the selected filters")
    if ids is not None and ids - {item["id"] for item in selected}:
        raise ProtocolError("Requested configuration conflicts with the selected filters")
    return selected


def _overrides(value, *, saved_states, allowed_overrides=None):
    # Parallelism is meaningful only for descriptors that explicitly expose it.
    supported = _OVERRIDES | ({'use_mp', 'num_procs'} & set(allowed_overrides or []))
    if not isinstance(value, dict) or set(value) - supported:
        raise ProtocolError("Unknown protocol override")
    result = copy.deepcopy(value)
    for key, limits in {"episodes": (1, 10_000), "max_steps": (1, 20_000),
                        "max_time_seconds": (1, 86_400), "warmup_steps": (0, 10_000),
                        "num_procs": (1, 20)}.items():
        if key in result:
            _integer(result[key], key, *limits)
    if 'use_mp' in result and type(result['use_mp']) is not bool:
        raise ProtocolError('use_mp must be a boolean')
    for key in ("robot_id", "controller"):
        if key in result:
            _text(result[key])
    if "eval_seeds" in result:
        result["eval_seeds"] = sorted(_unique(result["eval_seeds"], "eval_seeds",
            lambda x: _integer(x, "eval_seed", 0, 2**31 - 1)))
        if len(result["eval_seeds"]) > 100:
            raise ProtocolError("At most 100 evaluation seeds may be requested")
    if "initial_state_indices" in result:
        if not saved_states:
            raise ProtocolError("Saved initial-state selection only applies to LIBERO profiles")
        result["initial_state_indices"] = sorted(_unique(result["initial_state_indices"], "initial_state_indices",
            lambda x: _integer(x, "initial_state_index", 0, 49)))
        if "episodes" in result and result["episodes"] != len(result["initial_state_indices"]):
            raise ProtocolError("episodes must equal the number of selected saved initial states")
        result["episodes"] = len(result["initial_state_indices"])
    if saved_states and result.get("episodes", 50) > 50:
        raise ProtocolError("LIBERO has only 50 reference initial states per task")
    return result


def _missing_reasons(value, known_ids):
    if not isinstance(value, dict) or set(value) - (known_ids | {"*"}):
        raise ProtocolError("Dependency blockers name an unknown configuration")
    return {key: sorted(_unique(reasons, "dependency blocker reasons", _text)) for key, reasons in value.items()}


def expand_plan(protocol_id: str, *, expected_sha256: str | None = None,
                task_ids: list[str] | None = None, configuration_ids: list[str] | None = None,
                groups: dict[str, list[str]] | None = None, overrides: dict | None = None,
                dependency_blockers: dict[str, list[str]] | None = None) -> dict:
    """Freeze a complete, subset or custom plan with no engine/runtime dependency.

    Selecting official tasks/groups preserves their original per-configuration
    case dimensions. Any changed protocol parameter makes the plan custom.
    Missing dependencies add reasons; they never filter the requested cases.
    """
    protocol = get_protocol(protocol_id, expected_sha256=expected_sha256)
    configs = _configurations(protocol)
    selected = _select(configs, task_ids, configuration_ids, groups)
    saved_states = protocol["initialization"]["kind"] == "saved_initial_states"
    changes = _overrides({} if overrides is None else overrides, saved_states=saved_states,
                         allowed_overrides=protocol.get('allowed_overrides'))
    native_episode_ids = protocol["initialization"].get("episode_ids") if protocol["initialization"]["kind"] == "native_episode_ids" else None
    if native_episode_ids is not None and changes.get("episodes", protocol["defaults"]["episodes"]) > len(native_episode_ids):
        raise ProtocolError("Requested episodes exceed the fixed native episode-ID range")
    if "allowed_overrides" in protocol and set(changes) - set(protocol["allowed_overrides"]):
        raise ProtocolError("Protocol only permits overrides: " + ", ".join(protocol["allowed_overrides"]))
    missing = _missing_reasons({} if dependency_blockers is None else dependency_blockers,
                               {item["id"] for item in selected})
    reference_count = sum(item["episodes"] * len(item["eval_seeds"]) for item in selected)
    effective, deviations, cases = [], [], []
    for original in selected:
        config = copy.deepcopy(original)
        if saved_states:
            config["initial_state_indices"] = list(protocol["initialization"]["state_indices"])
        if protocol["initialization"]["kind"] == "simpler_native_grid" and changes.get("episodes", 0) > config["episodes"]:
            raise ProtocolError("Requested episodes exceed the selected native reset grid")
        before = copy.deepcopy(config)
        config.update(changes)
        if saved_states and "episodes" in changes and "initial_state_indices" not in changes:
            # A custom expansion may intentionally cover all fifty stored states,
            # even when the benchmark default selects only the first twenty.
            config["initial_state_indices"] = list(range(config["episodes"]))
        if saved_states and "initial_state_indices" not in changes:
            config["initial_state_indices"] = config["initial_state_indices"][:config["episodes"]]
        if saved_states and len(config["initial_state_indices"]) != config["episodes"]:
            raise ProtocolError("Saved initial-state dimensions disagree")
        for key in sorted(set(changes) | ({"initial_state_indices"} if saved_states else set())):
            if before.get(key) != config.get(key):
                deviations.append({"configuration_id": config["id"], "field": key,
                                   "reference": before.get(key), "requested": copy.deepcopy(config.get(key))})
        if len(cases) + config["episodes"] * len(config["eval_seeds"]) > MAX_CASES:
            raise ProtocolError("Requested case set exceeds the explicit metadata budget")
        config["sha256"] = digest(config)
        effective.append(config)
        reasons = copy.deepcopy(protocol["blockers"])
        reasons.extend({"code": "missing_dependency", "detail": reason}
                       for reason in sorted(set(missing.get("*", []) + missing.get(config["id"], []))))
        for eval_seed in config["eval_seeds"]:
            for ordinal in range(config["episodes"]):
                scenario = {"kind": protocol["initialization"]["kind"], "slot_index": ordinal,
                            "resolution": protocol["initialization"]["scenario_resolution"]}
                if saved_states:
                    scenario.update(init_state_index=config["initial_state_indices"][ordinal],
                                    initial_state_file_sha256=config["initial_states"]["sha256"])
                elif scenario["kind"] == "valid_seed_slots":
                    candidate_seed_start = 100000 * (1 + eval_seed)
                    _integer(candidate_seed_start, "candidate_seed_start", 0,
                             protocol["initialization"]["candidate_seed_max"])
                    scenario.update(candidate_seed_start=candidate_seed_start, actual_seed=None)
                elif scenario["kind"] == "native_rng_stream":
                    scenario["actual_episode_seed"] = None
                elif scenario["kind"] == "simpler_native_grid":
                    if config["variation_mode"] == "episode":
                        scenario["native_episode_id"] = config["object_range"][0] + ordinal
                    else:
                        ny = int(config["object_range"][1][2])
                        scenario["object_grid_indices"] = list(divmod(ordinal, ny))
                elif scenario["kind"] == "native_episode_ids":
                    scenario["native_episode_id"] = native_episode_ids[ordinal]
                else:
                    scenario["actual_layout_id"] = None
                policy_seed = None
                if protocol["initialization"].get("seed_rule") == "base_eval_seed_plus_episode_index":
                    policy_seed = eval_seed + ordinal
                    _integer(policy_seed, "policy_seed", 0, 2**31 - 1)
                elif protocol["initialization"].get("seed_rule") == "policy_rng_once_per_invocation":
                    policy_seed = eval_seed
                identity = {"protocol_sha256": protocol["sha256"], "configuration_sha256": config["sha256"],
                            "configuration_id": config["id"], "eval_seed": eval_seed,
                            "episode_index": ordinal, "scenario": scenario, "policy_seed": policy_seed}
                cases.append(dict(identity, case_id="case-" + digest(identity), task_id=config["task_id"],
                                  groups=copy.deepcopy(config["groups"]), status="BLOCKED", blockers=copy.deepcopy(reasons)))
    custom = bool(deviations) or protocol["scope_basis"] == "platform_custom_reference"
    classification = "custom" if custom else ("complete" if len(selected) == len(configs) else "official_subset")
    # A paired generalization base-task score requires both configuration halves.
    incomplete_groups = []
    if protocol["benchmark_id"] == "robodojo":
        for task_id in dict.fromkeys(item["task_id"] for item in selected):
            required = {item["id"] for item in configs if item["task_id"] == task_id}
            present = {item["id"] for item in selected if item["task_id"] == task_id}
            if required != present:
                incomplete_groups.append({"task_id": task_id, "missing_configuration_ids": sorted(required - present)})
    request = {"configuration_ids": [item["id"] for item in selected], "overrides": changes,
               "dependency_blockers": {key: missing[key] for key in sorted(missing)}}
    plan = {"schema_version": 1, "protocol": {"id": protocol_id, "version": protocol["version"],
            "sha256": protocol["sha256"], "benchmark_id": protocol["benchmark_id"], "scope_basis": protocol["scope_basis"]},
            "request": request, "classification": classification, "deviations": deviations,
            "official_execution_ready": False, "status": "BLOCKED", "configurations": effective,
            "protocol_expected_cases": protocol["expected_cases"], "reference_selected_cases": reference_count,
            "requested_cases": len(cases), "blocked_cases": len(cases), "cases": cases,
            "requested_base_tasks": len({item["task_id"] for item in selected}),
            "selected_configurations": len(selected), "incomplete_aggregation_groups": incomplete_groups,
            "statistics": copy.deepcopy(protocol["statistics"]),
            "statistics_are_reference_rules": True, "official_score_available": False,
            "effective_case_denominator": len(cases),
            "case_set_sha256": digest([item["case_id"] for item in cases])}
    plan["sha256"] = digest(plan)
    return plan


def verify_plan(plan: dict) -> None:
    """Verify version binding and deterministic reconstruction, including blockers."""
    try:
        if plan["sha256"] != digest({key: value for key, value in plan.items() if key != "sha256"}):
            raise ProtocolError("Frozen case plan content changed")
        expected = expand_plan(plan["protocol"]["id"], expected_sha256=plan["protocol"]["sha256"], **plan["request"])
    except (KeyError, TypeError) as exc:
        raise ProtocolError("Invalid frozen case plan") from exc
    if plan != expected:
        raise ProtocolError("Frozen case plan differs from its versioned selection and rules")
