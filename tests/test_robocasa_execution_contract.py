"""Metadata verifies reference coverage; it does not grant native admission."""
from collections import Counter

import pytest

from local_platform.evaluation_protocols import expand_plan, get_protocol, ProtocolError
from local_platform.robocasa_execution.contract import PROFILES, execution_contract


@pytest.mark.parametrize("profile", PROFILES)
def test_full_reference_preserves_all_2500_positions_and_real_seed_scope(profile):
    plan = expand_plan(profile)
    value = execution_contract(plan)
    assert value["requested_cases"] == 2500
    assert set(Counter(item["task_id"] for item in value["cases"]).values()) == {50}
    assert value["eval_seeds"] == [7]
    assert value["discarded_constructor_resets_per_task"] == 1
    assert value["cases"][0]["scenario"]["slot_index"] == 0
    assert "candidate_seed" not in value["cases"][0]["scenario"]
    assert not value["reset_prefix_replay_without_actions_verified"]
    assert not value["official_score_available"]
    old = profile[:-1] + "1"
    assert get_protocol(profile)["supersedes"] == old
    with pytest.raises(ProtocolError):
        get_protocol(old)


def test_custom_seed_streams_preserve_all_cases_and_do_not_interleave_rng():
    profile = PROFILES[0]
    ids = [item["id"] for item in get_protocol(profile)["configurations"][:2]]
    plan = expand_plan(profile, configuration_ids=ids, overrides={"episodes": 2, "eval_seeds": [7, 8]})
    assert plan["classification"] == "custom"
    value = execution_contract(plan)
    assert len(value["cases"]) == 8
    assert [item["eval_seed"] for item in value["cases"]] == [7] * 4 + [8] * 4
    assert {item["case_id"] for item in value["cases"]} == {item["case_id"] for item in plan["cases"]}


@pytest.mark.parametrize("override", [{"max_steps": 1}, {"episodes": 51}, {"robot_id": "Panda"},
                                     {"controller": "OSC_POSE"}, {"warmup_steps": 1}])
def test_native_conditions_cannot_be_silently_weakened(override):
    profile = PROFILES[0]
    plan = expand_plan(profile, configuration_ids=[get_protocol(profile)["configurations"][0]["id"]], overrides=override)
    with pytest.raises(ValueError):
        execution_contract(plan)


def test_missing_dependency_blocks_without_dropping_a_case():
    profile = PROFILES[0]
    plan = expand_plan(profile, configuration_ids=[get_protocol(profile)["configurations"][0]["id"]],
                       dependency_blockers={"*": ["asset bytes unavailable"]})
    assert plan["requested_cases"] == 50
    with pytest.raises(ValueError, match="missing dependencies"):
        execution_contract(plan)
