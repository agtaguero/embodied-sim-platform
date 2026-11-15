import pytest

from local_platform.evaluation_protocols import ProtocolError, expand_plan
from local_platform.simpler_execution.contract import execution_contract, PROTOCOL_ID
from local_platform.simpler_execution.native import invocation, official_invocations


def test_complete_contract_preserves_official_invocations_and_separate_seed_scopes():
    plan = expand_plan(PROTOCOL_ID)
    contract = execution_contract(plan)
    assert plan["classification"] == "complete" and plan["requested_cases"] == 576
    assert len(contract["streams"]) == 24
    assert [invocation(row["task_id"], row["checkpoint_id"], row["eval_seed"],
                       episodes=row["requested_cases"]) for row in contract["streams"]] == official_invocations()
    for stream in contract["streams"]:
        assert stream["native_episode_ids"] == list(range(24))
        cases = [case for case in plan["cases"] if case["case_id"] in stream["case_ids"]]
        assert all(case["policy_seed"] == stream["eval_seed"] for case in cases)
        assert [case["scenario"]["native_episode_id"] for case in cases] == list(range(24))
        assert all("actual_episode_seed" not in case["scenario"] for case in cases)
    assert not contract["official_score_available"] and not plan["official_execution_ready"]


def test_custom_budget_preserves_episode_prefix_and_native_horizon():
    plan = expand_plan(PROTOCOL_ID, overrides={"episodes": 2, "eval_seeds": [7]})
    assert plan["classification"] == "custom" and plan["requested_cases"] == 16
    assert {row["field"] for row in plan["deviations"]} == {"episodes", "eval_seeds"}
    contract = execution_contract(plan)
    assert len(contract["streams"]) == 8
    assert {row["max_steps"] for row in contract["streams"]} == {60, 120}
    assert all(row["native_episode_ids"] == [0, 1] and row["eval_seed"] == 7 for row in contract["streams"])


@pytest.mark.parametrize("override", [{"episodes": 25}, {"max_steps": 1}, {"warmup_steps": 5}, {"robot_id": "panda"}])
def test_unsupported_native_rule_changes_are_rejected_before_plan_creation(override):
    with pytest.raises(ProtocolError):
        expand_plan(PROTOCOL_ID, overrides=override)


def test_missing_dependencies_block_execution_without_removing_cases():
    plan = expand_plan(PROTOCOL_ID, overrides={"episodes": 1, "eval_seeds": [0]},
                       dependency_blockers={"*": ["checkpoint absent"]})
    assert plan["requested_cases"] == 8
    with pytest.raises(ValueError, match="dependency blockers"):
        execution_contract(plan)
