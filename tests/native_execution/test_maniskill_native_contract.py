import pytest

from local_platform.evaluation_protocols import expand_plan, get_protocol
from local_platform.maniskill_execution.contract import execution_contract

REFERENCE = "maniskill-ppo-readme-example.v1"
CUSTOM = "maniskill-ppo-checkpoints.v1"


def test_readme_recipe_and_candidate_checkpoint_scope_are_distinct():
    official, custom = expand_plan(REFERENCE), expand_plan(CUSTOM)
    assert official["classification"] == "complete" and official["requested_cases"] == 20
    assert custom["classification"] == "custom" and custom["requested_cases"] == 520
    assert custom["selected_configurations"] == 26 and custom["requested_base_tasks"] == 11
    for plan in (official, custom):
        value = execution_contract(plan)
        assert not value["official_score_available"] and not plan["official_execution_ready"]
        assert all(c["policy_seed"] is None and c["scenario"]["actual_episode_seed"] is None
                   for c in plan["cases"])
        for stream in value["streams"]:
            assert stream["num_eval_steps"] == stream["max_steps"] * 20
            assert len(stream["case_ids"]) == 20
    assert execution_contract(official)["streams"][0]["num_eval_steps"] == 1000
    rollball = next(s for s in execution_contract(custom)["streams"] if s["task_id"] == "RollBall-v1")
    assert rollball["num_eval_steps"] == 1600


def test_custom_seeds_are_separate_continuous_streams_with_same_checkpoint():
    plan = expand_plan(REFERENCE, overrides={"eval_seeds": [1, 9], "episodes": 2})
    contract = execution_contract(plan)
    assert plan["classification"] == "custom"
    assert [s["eval_seed"] for s in contract["streams"]] == [1, 9]
    assert [s["num_eval_steps"] for s in contract["streams"]] == [100, 100]
    assert len({c for s in contract["streams"] for c in s["case_ids"]}) == 4
    assert len({s["checkpoint_sha256"] for s in contract["streams"]}) == 1


@pytest.mark.parametrize("overrides", [{"max_steps": 10}, {"warmup_steps": 10},
                                       {"robot_id": "panda_stick"}, {"controller": "pd_ee_delta_pos"}])
def test_native_contract_rejects_semantic_changes_even_in_custom_plans(overrides):
    with pytest.raises(ValueError, match="only permits"):
        execution_contract(expand_plan(REFERENCE, overrides=overrides))


def test_explicit_blocker_cannot_be_bypassed_by_native_binding():
    config = get_protocol(REFERENCE)["configurations"][0]["id"]
    plan = expand_plan(REFERENCE, dependency_blockers={config: ["missing checkpoint"]})
    with pytest.raises(ValueError, match="dependency"):
        execution_contract(plan)


def test_visual_default_seven_ordered_task_streams_without_checkpoint_bindings():
    from local_platform.maniskill_execution.contract import VISUAL_PROTOCOL
    plan = expand_plan(VISUAL_PROTOCOL)
    streams = execution_contract(plan)["streams"]
    assert [(s["task_id"], s["max_steps"], s["action_dimension"]) for s in streams] == [
        ("PushCube-v1", 50, 8), ("PickCube-v1", 50, 8), ("PegInsertionSide-v1", 100, 8),
        ("PushT-v1", 100, 7), ("OpenCabinetDrawer-v1", 100, 13), ("AnymalC-Reach-v1", 200, 12),
        ("UnitreeG1PlaceAppleInBowl-v1", 100, 25)]
    assert all(s["environment_seed"] == 0 and s["eval_seed"] == 7 and s["requested_cases"] == 100
               and "checkpoint_id" not in s for s in streams)
    assert {c["policy_seed"] for c in plan["cases"]} == {7}
    assert all(c["warmup_steps"] == 0 and c["reconfiguration_freq"] == 1 and c["observation_mode"] == "rgb"
               for c in plan["configurations"])
    assert [case for stream in streams for case in stream["case_ids"]] == [c["case_id"] for c in plan["cases"]]
    with pytest.raises(ValueError, match="one continuous"):
        execution_contract(expand_plan(VISUAL_PROTOCOL, overrides={"eval_seeds": [0, 1]}))
