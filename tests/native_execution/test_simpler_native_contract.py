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


def test_matching_contract_resolves_all_official_presets_and_continuous_seed_streams():
    from collections import Counter
    from pathlib import Path

    from local_platform.simpler_execution import matching
    plan = expand_plan(matching.PROTOCOL)
    configs = plan["configurations"]
    bindings = matching.presets(Path(__file__).resolve().parents[2], configs)
    streams = execution_contract(plan)["streams"]
    totals = Counter()
    for stream in streams:
        totals[stream["robot"], stream["eval_seed"]] += stream["requested_cases"]
        preset = bindings[stream["configuration_id"]]
        argv = matching.invocation(preset, "other-trained-model", "/tmp/example")
        assert argv[argv.index("--sim-freq") + 1] == ("513" if stream["robot"] == "Google Robot" else "500")
        assert ("--enable-raytracing" in argv) == ("Drawer" in stream["task_id"])
        assert "--seed" not in argv and "checkpoint_id" not in stream
        if "native_episode_ids" in stream:
            assert stream["native_episode_ids"] == list(range(stream["requested_cases"]))
    assert totals == {(robot, seed): n for robot, n in (("Google Robot", 864), ("WidowX", 96)) for seed in (0, 2, 4)}
    assert len({(s["configuration_id"], s["eval_seed"]) for s in streams}) == 744
    assert sum(s["requested_cases"] for s in streams) == 2880
    with pytest.raises(ProtocolError, match="grid"):
        expand_plan(matching.PROTOCOL, overrides={"episodes": 61})


def test_matching_scores_keep_robots_and_unequal_configuration_denominators_separate():
    from local_platform.simpler_execution.service import robot_scores

    streams = [{"robot": robot, "task_id": "pick", "eval_seed": seed, "metrics": {"success": rate},
                "evaluated_cases": n, "results_complete": True}
               for robot in ("Google Robot", "WidowX") for seed in (0, 2, 4)
               for rate, n in ((1, 3), (0, 1))]
    streams[-1]["results_complete"] = False
    scores = robot_scores({"classification": "complete", "streams": streams})
    assert scores["Google Robot"]["tasks"]["pick"] == {"mean_success": .75, "seeds": {0: .75, 2: .75, 4: .75}}
    assert scores["WidowX"] == {"complete": False, "tasks": {"pick": {"seeds": {0: .75, 2: .75}, "mean_success": None}}}


def test_matching_reconstructs_identical_native_argv_after_json_freezing(tmp_path):
    import json
    from pathlib import Path
    from local_platform.evaluation_protocols import get_protocol
    from local_platform.simpler_execution import matching

    project = Path(__file__).resolve().parents[2]
    selected = matching.presets(project, get_protocol(matching.PROTOCOL)["configurations"])
    for preset in selected.values():
        frozen = json.loads(json.dumps(preset, sort_keys=True))
        assert matching.invocation(preset, "octo-small", tmp_path) == matching.invocation(frozen, "octo-small", tmp_path)
