"""Reference scope, deterministic identities and evidence never imply admission."""
from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter

import pytest

from local_platform.evaluation_protocols import (
    ProtocolError, digest, expand_plan, get_protocol, inspect_sources, list_protocols, verify_plan,
)
from local_platform.evaluation_protocols import catalog, planning


LIBERO = "libero-full130-reference.v1"
ADAPTER = "libero-full130-platform-adapter.v2"
ROBOTWIN = "robotwin-easy-hard.v2"
PRETRAIN = "robocasa-target50-pretrain.v2"
TARGET = "robocasa-target50-target.v2"
ROBODOJO = "robodojo-simulation42.v1"
MANISKILL = "maniskill-ppo-readme-example.v1"
MANISKILL_CUSTOM = "maniskill-ppo-checkpoints.v1"
SIMPLER = "simpler-octo-bridge.v1"
EXPECTED = {"robodojo-simulation42.v2": (42, 54, 6300), "simpler-visual-matching.v1": (13, 248, 2880), "maniskill-visual-default.v1": (7, 7, 700), "libero-vla-default.v1": (40, 40, 2000), "libero-benchmark-default.v2": (130, 130, 2600), "libero-benchmark-default.v1": (130, 130, 2600),
            LIBERO: (130, 130, 6500), ADAPTER: (130, 130, 6500),
            ROBOTWIN: (50, 100, 10000), PRETRAIN: (50, 50, 2500),
            TARGET: (50, 50, 2500), ROBODOJO: (42, 54, 6300),
            MANISKILL: (1, 1, 20), MANISKILL_CUSTOM: (11, 26, 520), SIMPLER: (4, 8, 576)}


@pytest.fixture(scope="module")
def full_plans():
    # Each large reference plan is expanded once; later checks use small subsets.
    return {identifier: expand_plan(identifier) for identifier in EXPECTED}


@pytest.mark.parametrize("identifier", EXPECTED)
def test_complete_reference_case_counts_keep_every_blocked_member(identifier, full_plans):
    tasks, configurations, count = EXPECTED[identifier]
    plan = full_plans[identifier]
    assert plan["requested_base_tasks"] == tasks
    assert plan["selected_configurations"] == configurations
    assert plan["protocol_expected_cases"] == plan["reference_selected_cases"] == count
    assert plan["requested_cases"] == plan["blocked_cases"] == len(plan["cases"]) == count
    assert plan["effective_case_denominator"] == count
    assert plan["statistics_are_reference_rules"] and not plan["official_score_available"]
    assert len({case["case_id"] for case in plan["cases"]}) == count
    assert all(case["status"] == "BLOCKED" and case["blockers"] for case in plan["cases"])
    assert not plan["official_execution_ready"]
    assert plan["classification"] == ("custom" if identifier in {ADAPTER, MANISKILL_CUSTOM} else "complete")


def test_catalog_lists_only_pinned_metadata_and_returns_independent_snapshots():
    listed = list_protocols()
    assert {item["id"]: item["expected_cases"] for item in listed} == {
        **{identifier: dimensions[2] for identifier, dimensions in EXPECTED.items() if identifier not in {ROBODOJO, "libero-benchmark-default.v2", ROBOTWIN, PRETRAIN, TARGET, "libero-benchmark-default.v1", "libero-full130-reference.v1", "libero-full130-platform-adapter.v2"}},
        "robotwin-serial-native.v3": 10000,
        "robocasa-pretrain-default.v4": 2500}
    assert all(not item["executable"] for item in listed)
    first = get_protocol(LIBERO)
    first["defaults"]["max_steps"] = 1
    first["configurations"].clear()
    assert get_protocol(LIBERO)["defaults"]["max_steps"] == 600
    assert len(get_protocol(LIBERO)["configurations"]) == 130
    for item in listed:
        protocol = get_protocol(item["id"], expected_sha256=item["sha256"])
        for source in protocol["sources"]:
            assert len(source["revision"]) == 40
            assert source["files"]
            assert all(len(record["sha256"]) == 64 for record in source["files"])


def test_robotwin_current_revision_retires_v1_and_preserves_exact_exception_denominator():
    new = get_protocol(ROBOTWIN)
    assert new["supersedes"] == "robotwin-easy-hard.v1"
    assert not (catalog.CATALOG_DIRECTORY / "robotwin-easy-hard.v1.json").exists()
    with pytest.raises(ProtocolError, match="Unknown versioned"):
        get_protocol("robotwin-easy-hard.v1")
    rule = new["initialization"]["zero_returned_action_exception"]
    assert rule["consecutive_limit"] == 5 and rule["expert_or_setup_skips_reset_counter"] is False
    assert "returned take_action" in new["initialization"]["policy_failure_rule"]
    io = new["execution_contract"]
    assert io["action_dimensions"] == 14 and io["action_type"] == "qpos"
    assert not io["arm_fallback"] and not io["camera_fallback"]
    assert io["instruction_generator_test_num"] == 100
    paths = {item["path"] for item in new["sources"][0]["files"]}
    assert {"envs/robot/robot.py", "env_cfg/task_config/_camera_config.yml",
            "description/utils/generate_episode_instructions.py"} <= paths
    assert all(config["source_path"] in paths for config in new["configurations"])
    plan = expand_plan(ROBOTWIN, configuration_ids=["stack_blocks_two:hard"])
    assert plan["requested_cases"] == plan["blocked_cases"] == 100
    assert all(case["scenario"]["actual_seed"] is None for case in plan["cases"])


def test_libero_reference_and_existing_adapter_have_distinct_rollout_rules(full_plans):
    reference, adapter = full_plans[LIBERO], full_plans[ADAPTER]
    expected_suites = {"libero_10": 10, "libero_90": 90, "libero_goal": 10,
                       "libero_object": 10, "libero_spatial": 10}
    assert Counter(item["groups"]["suite"] for item in reference["configurations"]) == expected_suites
    assert all(item["max_steps"] == 600 and item["warmup_steps"] == 5
               and item["warmup_action"] == [0.0] * 7 for item in reference["configurations"])
    horizons = {"libero_spatial": 220, "libero_object": 280, "libero_goal": 300,
                "libero_10": 520, "libero_90": 400}
    assert all(item["max_steps"] == horizons[item["groups"]["suite"]]
               and item["warmup_steps"] == 10 and item["warmup_action"][-1] == -1
               for item in adapter["configurations"])
    assert reference["protocol"]["scope_basis"] == "user_full_coverage_over_reference_rules"
    assert get_protocol(LIBERO)["reference_coverage"]["episodes_in_pinned_evaluate_py"] == 20
    assert [case["scenario"]["init_state_index"] for case in reference["cases"][:50]] == list(range(50))
    assert all(case["policy_seed"] is None for case in reference["cases"])
    assert [case["policy_seed"] for case in adapter["cases"][:50]] == list(range(42, 92))
    assert reference["cases"][0]["case_id"] != adapter["cases"][0]["case_id"]


def test_historical_platform_v2_keeps_its_pin_and_reports_current_source_drift():
    current = get_protocol(ADAPTER)
    directory = catalog.CATALOG_DIRECTORY
    assert hashlib.sha256((directory / (LIBERO + ".json")).read_bytes()).hexdigest() == "497e79403b3eae56ae667998e9840117e595ddf6be492378e2f627990f566e33"
    platform = next(source for source in current["sources"] if source["id"] == "platform")
    assert platform["revision"] == "2b2ce5633daac0609375460fd1dd76335db1c09a"
    refreshed = platform["files"][0]
    assert refreshed["path"] == "local_platform/integration/bindings.py"
    assert refreshed["sha256"] == "f42d3df8823d207628e73764df8f5da7b6d009962f7dd0365ebc177af19d00bc"
    actual = hashlib.sha256((directory.parents[1] / refreshed["path"]).read_bytes()).hexdigest()
    inspected = inspect_sources(ADAPTER, {"platform": directory.parents[1]})
    row = next(item for item in inspected["files"] if item["path"] == refreshed["path"])
    assert row["actual"] == actual
    assert row["status"] == ("matched" if actual == refreshed["sha256"] else "mismatch")


def test_retired_platform_protocol_is_absent_and_cannot_create_plans():
    retired = "libero-full130-platform-adapter.v1"
    assert not (catalog.CATALOG_DIRECTORY / (retired + ".json")).exists()
    assert retired not in {item["id"] for item in list_protocols()}
    with pytest.raises(ProtocolError, match="Unknown versioned protocol"):
        get_protocol(retired)
    with pytest.raises(ProtocolError, match="Unknown versioned protocol"):
        expand_plan(retired)


def test_robotwin_valid_slots_never_claim_unchecked_actual_seeds(full_plans):
    plan = full_plans[ROBOTWIN]
    assert Counter(config["groups"]["difficulty"] for config in plan["configurations"]) == {
        "easy": 50, "hard": 50}
    assert all(config["robot_id"] == "aloha-agilex" for config in plan["configurations"])
    for config in plan["configurations"]:
        clean = config["groups"]["difficulty"] == "easy"
        assert config["native_task_config"] == ("demo_clean" if clean else "demo_randomized")
        assert config["instruction_split"] == ("seen" if clean else "unseen")
    assert all(case["scenario"]["actual_seed"] is None
               and case["scenario"]["candidate_seed_start"] == 100000 for case in plan["cases"])
    assert [case["scenario"]["slot_index"] for case in plan["cases"][:100]] == list(range(100))
    custom = expand_plan(ROBOTWIN, configuration_ids=["adjust_bottle:easy"], overrides={"eval_seeds": [1]})
    assert custom["classification"] == "custom"
    assert all(case["scenario"]["candidate_seed_start"] == 200000
               and case["scenario"]["actual_seed"] is None for case in custom["cases"])


def test_robotwin_candidate_seed_start_respects_native_uint32_rng_limit():
    plan = expand_plan(ROBOTWIN, configuration_ids=["adjust_bottle:easy"],
                       overrides={"eval_seeds": [42948]})
    assert plan["requested_cases"] == 100 and plan["classification"] == "custom"
    assert all(case["scenario"]["candidate_seed_start"] == 4294900000
               and case["scenario"]["actual_seed"] is None for case in plan["cases"])
    with pytest.raises(ProtocolError, match="candidate_seed_start"):
        expand_plan(ROBOTWIN, configuration_ids=["adjust_bottle:easy"],
                    overrides={"eval_seeds": [42949]})


def test_robocasa_has_two_scene_protocols_and_no_smoke_horizon_for_missing_tasks(full_plans):
    for identifier, split in ((PRETRAIN, "pretrain"), (TARGET, "target")):
        plan = full_plans[identifier]
        assert Counter(config["groups"]["task_group"] for config in plan["configurations"]) == {
            "atomic_seen": 18, "composite_seen": 16, "composite_unseen": 16}
        assert all(config["groups"]["split"] == split and config["robot_id"] == "PandaOmron"
                   and 450 <= config["max_steps"] <= 4350 for config in plan["configurations"])
        unsupported = get_protocol(identifier)["unsupported_registry_tasks"]
        assert len(unsupported) == len(set(unsupported)) == 48
        assert not set(unsupported) & {config["task_id"] for config in plan["configurations"]}
        assert all(case["scenario"]["actual_layout_id"] is None for case in plan["cases"])
    assert full_plans[PRETRAIN]["case_set_sha256"] != full_plans[TARGET]["case_set_sha256"]


def test_robodojo_exact_configuration_mapping_and_6300_count_formula(full_plans):
    plan = full_plans[ROBODOJO]
    configs = {config["id"]: config for config in plan["configurations"]}
    generalization = {"stack_bowls", "push_T", "pack_objects_into_box", "fold_clothes",
                      "hang_mugs", "sweep_blocks", "pour_liquid_into_cup", "make_toast",
                      "arrange_largest_number", "sort_nesting_dolls_by_size",
                      "store_laptop_and_headphones", "stack_blocks"}
    expected_random = {name + "_random" for name in generalization}
    assert {name for name in configs if name.endswith("_random")} == expected_random
    assert Counter(config["groups"]["dimension"] for config in configs.values()) == {
        "generalization": 24, "memory": 6, "precision": 8, "long-horizon": 8, "open": 8}
    assert Counter(config["episodes"] for config in configs.values()) == {25: 24, 50: 30}
    assert Counter(case["eval_seed"] for case in plan["cases"]) == {0: 2100, 1: 2100, 2: 2100}
    assert (24 * 25 + 30 * 50) * 3 == plan["requested_cases"]
    for name, config in configs.items():
        assert config["source_path"] == f"task/RoboDojo/tasks/{name}.py"
        assert config["config_path"] == f"task/RoboDojo/config/{name}.yml"
        assert len(config["source_git_blob_sha1"]) == len(config["config_git_blob_sha1"]) == 40
        assert config["task_id"] == name.removesuffix("_random")
        assert config["max_steps"] is None and config["max_time_seconds"] is None
    assert {name for name, config in configs.items()
            if config["robot_id"] == "dual_x5_and_franka_competition"} == {
                "imitate_sorting_sequence", "make_kong", "play_tic_tac_toe"}
    assert not plan["incomplete_aggregation_groups"]


def test_subset_order_and_case_ids_equal_the_corresponding_complete_plan(full_plans):
    task_ids = ["adjust_bottle", "blocks_ranking_rgb"]
    subset = expand_plan(ROBOTWIN, task_ids=task_ids)
    reordered = expand_plan(ROBOTWIN, task_ids=list(reversed(task_ids)))
    assert subset == reordered
    expected_cases = [case for case in full_plans[ROBOTWIN]["cases"] if case["task_id"] in task_ids]
    assert subset["cases"] == expected_cases
    assert subset["classification"] == "official_subset"
    assert subset["requested_cases"] == subset["reference_selected_cases"] == 400
    assert subset["protocol_expected_cases"] == 10000
    assert expand_plan(ROBOTWIN, groups={"difficulty": ["hard"]})["requested_cases"] == 5000
    verify_plan(subset)


def test_parameter_changes_are_custom_but_equal_reference_values_are_not():
    identifier = get_protocol(LIBERO)["configurations"][0]["id"]
    original = expand_plan(LIBERO, task_ids=[identifier])
    equal = expand_plan(LIBERO, task_ids=[identifier], overrides={"episodes": 50, "max_steps": 600,
                         "warmup_steps": 5, "initial_state_indices": list(range(50))})
    assert equal["classification"] == "official_subset" and not equal["deviations"]
    assert equal["cases"] == original["cases"]
    shorter = expand_plan(LIBERO, task_ids=[identifier], overrides={"episodes": 2})
    assert shorter["classification"] == "custom"
    assert shorter["requested_cases"] == 2 and shorter["reference_selected_cases"] == 50
    assert shorter["effective_case_denominator"] == 2
    assert shorter["statistics_are_reference_rules"] and not shorter["official_score_available"]
    assert shorter["protocol_expected_cases"] == 6500
    assert {change["field"] for change in shorter["deviations"]} == {"episodes", "initial_state_indices"}
    chosen = expand_plan(LIBERO, task_ids=[identifier], overrides={"initial_state_indices": [49, 0]})
    assert [case["scenario"]["init_state_index"] for case in chosen["cases"]] == [0, 49]
    assert chosen["classification"] == "custom"
    verify_plan(chosen)


@pytest.mark.parametrize("override", [
    {"max_steps": 601}, {"warmup_steps": 0}, {"robot_id": "custom_panda"},
    {"controller": "custom_controller"}, {"eval_seeds": [7]}, {"max_time_seconds": 120},
])
def test_each_supported_semantic_override_downgrades_reference_classification(override):
    identifier = get_protocol(LIBERO)["configurations"][0]["id"]
    plan = expand_plan(LIBERO, configuration_ids=[identifier], overrides=override)
    assert plan["classification"] == "custom" and plan["deviations"]
    assert not plan["official_execution_ready"]


def test_dependency_failure_adds_evidence_without_changing_cases_or_denominator():
    selected = ["adjust_bottle:easy", "adjust_bottle:hard"]
    original = expand_plan(ROBOTWIN, configuration_ids=selected)
    blocked = expand_plan(ROBOTWIN, configuration_ids=selected, dependency_blockers={
        "*": ["model_missing"], "adjust_bottle:hard": ["asset_missing"]})
    assert blocked["requested_cases"] == blocked["blocked_cases"] == original["requested_cases"] == 200
    assert blocked["reference_selected_cases"] == 200 and blocked["protocol_expected_cases"] == 10000
    assert blocked["case_set_sha256"] == original["case_set_sha256"]
    assert [case["case_id"] for case in blocked["cases"]] == [case["case_id"] for case in original["cases"]]
    assert blocked["classification"] == "official_subset"
    for case in blocked["cases"]:
        reasons = {reason["detail"] for reason in case["blockers"] if reason["code"] == "missing_dependency"}
        assert reasons == ({"model_missing", "asset_missing"} if case["groups"]["difficulty"] == "hard"
                           else {"model_missing"})
    verify_plan(blocked)


def test_each_case_owns_its_blocker_snapshot():
    plan = expand_plan(ROBOTWIN, configuration_ids=["adjust_bottle:easy"])
    original = copy.deepcopy(plan["cases"][1]["blockers"])
    plan["cases"][0]["blockers"][0]["detail"] = "consumer annotation"
    assert plan["cases"][1]["blockers"] == original


def test_half_generalization_pair_stays_incomplete_and_task_selection_includes_both_halves():
    half = expand_plan(ROBODOJO, configuration_ids=["stack_bowls"])
    assert half["requested_cases"] == 75 and half["classification"] == "official_subset"
    assert half["incomplete_aggregation_groups"] == [
        {"task_id": "stack_bowls", "missing_configuration_ids": ["stack_bowls_random"]}]
    pair = expand_plan(ROBODOJO, task_ids=["stack_bowls"])
    assert pair["requested_cases"] == 150 and pair["selected_configurations"] == 2
    assert not pair["incomplete_aggregation_groups"]
    assert pair["protocol_expected_cases"] == half["protocol_expected_cases"] == 6300


@pytest.mark.parametrize("selection", [
    {"task_ids": []}, {"task_ids": ["adjust_bottle", "adjust_bottle"]},
    {"task_ids": ["missing_task"]}, {"configuration_ids": []},
    {"configuration_ids": ["adjust_bottle:easy", "adjust_bottle:easy"]},
    {"configuration_ids": ["missing_configuration"]}, {"groups": {"missing_group": ["easy"]}},
    {"groups": {"difficulty": ["easy", "easy"]}}, {"groups": {"difficulty": ["unknown"]}},
    {"configuration_ids": ["adjust_bottle:easy"], "groups": {"difficulty": ["hard"]}},
    {"task_ids": ["adjust_bottle"], "configuration_ids": ["blocks_ranking_rgb:easy"]},
    {"dependency_blockers": {"unknown": ["missing"]}},
    {"dependency_blockers": {"*": []}},
])
def test_invalid_or_conflicting_selections_fail_without_silent_omission(selection):
    with pytest.raises(ProtocolError):
        expand_plan(ROBOTWIN, **selection)


@pytest.mark.parametrize("override", [
    {"episodes": 0}, {"episodes": True}, {"episodes": 51}, {"max_steps": 0},
    {"max_steps": 20001}, {"warmup_steps": -1}, {"max_time_seconds": 0},
    {"eval_seeds": []}, {"eval_seeds": [-1]}, {"eval_seeds": [2**31]},
    {"eval_seeds": [True]}, {"eval_seeds": [0, 0]}, {"eval_seeds": list(range(101))},
    {"initial_state_indices": [50]}, {"initial_state_indices": [0, 0]},
    {"initial_state_indices": [False]}, {"initial_state_indices": [0, 49], "episodes": 1},
    {"robot_id": ""}, {"controller": " "}, {"unverified_parameter": 1},
])
def test_invalid_custom_dimensions_are_rejected(override):
    identifier = get_protocol(LIBERO)["configurations"][0]["id"]
    with pytest.raises(ProtocolError):
        expand_plan(LIBERO, task_ids=[identifier], overrides=override)


def test_wrong_initialization_type_seed_overflow_and_case_budget_are_explicit(monkeypatch):
    with pytest.raises(ProtocolError, match="Saved initial-state selection"):
        expand_plan(ROBOTWIN, task_ids=["adjust_bottle"], overrides={"initial_state_indices": [0]})
    identifier = get_protocol(ADAPTER)["configurations"][0]["id"]
    with pytest.raises(ProtocolError, match="policy_seed"):
        expand_plan(ADAPTER, task_ids=[identifier], overrides={"eval_seeds": [2**31 - 1], "episodes": 2})
    monkeypatch.setattr(planning, "MAX_CASES", 99)
    with pytest.raises(ProtocolError, match="metadata budget"):
        expand_plan(ROBOTWIN, configuration_ids=["adjust_bottle:easy"])


def test_frozen_version_and_content_checks_reject_tampering_even_after_resigning():
    with pytest.raises(ProtocolError, match="Unknown versioned"):
        get_protocol("robotwin-easy-hard.v999")
    with pytest.raises(ProtocolError, match="frozen binding"):
        expand_plan(ROBOTWIN, expected_sha256="0" * 64)
    plan = expand_plan(ROBOTWIN, configuration_ids=["adjust_bottle:easy"])
    changed = copy.deepcopy(plan)
    changed["cases"].pop()
    with pytest.raises(ProtocolError, match="content changed"):
        verify_plan(changed)
    changed["sha256"] = digest({key: value for key, value in changed.items() if key != "sha256"})
    with pytest.raises(ProtocolError, match="versioned selection"):
        verify_plan(changed)
    wrong_version = copy.deepcopy(plan)
    wrong_version["protocol"]["sha256"] = "0" * 64
    wrong_version["sha256"] = digest({key: value for key, value in wrong_version.items() if key != "sha256"})
    with pytest.raises(ProtocolError, match="frozen binding"):
        verify_plan(wrong_version)


def _write_catalog(directory, protocol):
    descriptor = dict(protocol)
    descriptor.pop("sha256", None)
    raw = (json.dumps(descriptor, ensure_ascii=False) + "\n").encode()
    filename = descriptor["id"] + ".json"
    directory.mkdir()
    (directory / filename).write_bytes(raw)
    (directory / "index.json").write_text(json.dumps({"schema_version": 1, "protocols": [
        {"id": descriptor["id"], "file": filename, "sha256": hashlib.sha256(raw).hexdigest()}]}))
    return directory / filename


def test_descriptor_byte_changes_require_a_new_frozen_binding(tmp_path, monkeypatch):
    reference = get_protocol(ROBOTWIN)
    directory = tmp_path / "catalog"
    path = _write_catalog(directory, reference)
    monkeypatch.setattr(catalog, "CATALOG_DIRECTORY", directory)
    assert get_protocol(ROBOTWIN, expected_sha256=reference["sha256"])["sha256"] == reference["sha256"]
    path.write_text(path.read_text() + " ")
    with pytest.raises(ProtocolError, match="descriptor bytes changed"):
        get_protocol(ROBOTWIN)


def test_new_protocol_version_uses_same_schema_and_cannot_rebind_old_digest(tmp_path, monkeypatch):
    reference = get_protocol(ROBOTWIN)
    updated = copy.deepcopy(reference)
    updated.update(id="robotwin-easy-hard.v3", version=3)
    directory = tmp_path / "catalog"
    _write_catalog(directory, updated)
    monkeypatch.setattr(catalog, "CATALOG_DIRECTORY", directory)
    loaded = get_protocol("robotwin-easy-hard.v3")
    assert loaded["schema_version"] == 1 and loaded["version"] == 3
    assert loaded["sha256"] != reference["sha256"]
    plan = expand_plan(loaded["id"], expected_sha256=loaded["sha256"],
                       configuration_ids=["adjust_bottle:easy"])
    assert plan["protocol"]["version"] == 3
    verify_plan(plan)
    with pytest.raises(ProtocolError, match="frozen binding"):
        get_protocol("robotwin-easy-hard.v3", expected_sha256=reference["sha256"])
    with pytest.raises(ProtocolError, match="frozen binding"):
        expand_plan("robotwin-easy-hard.v3", expected_sha256=reference["sha256"],
                    configuration_ids=["adjust_bottle:easy"])


@pytest.mark.parametrize("identifier,version", [("robotwin-easy-hard.v1", 2), ("robotwin-easy-hard.v2", 1)])
def test_protocol_id_and_version_number_cannot_disagree(identifier, version, tmp_path, monkeypatch):
    protocol = get_protocol(ROBOTWIN)
    protocol.update(id=identifier, version=version)
    directory = tmp_path / "catalog"
    _write_catalog(directory, protocol)
    monkeypatch.setattr(catalog, "CATALOG_DIRECTORY", directory)
    with pytest.raises(ProtocolError, match="positive version number"):
        get_protocol(identifier)


def test_version_descriptor_rejects_coverage_count_drift(tmp_path, monkeypatch):
    protocol = get_protocol(ROBOTWIN)
    protocol["expected_cases"] -= 100
    directory = tmp_path / "catalog"
    _write_catalog(directory, protocol)
    monkeypatch.setattr(catalog, "CATALOG_DIRECTORY", directory)
    with pytest.raises(ProtocolError, match="coverage count differs"):
        get_protocol(ROBOTWIN)


def _source_fixture(monkeypatch, source_files, configurations=None):
    protocol = {"id": "fixture.v1", "benchmark_id": "fixture", "sha256": "a" * 64,
                "sources": [{"id": "fixture", "files": source_files}],
                "configurations": configurations or []}
    monkeypatch.setattr(catalog, "get_protocol", lambda *args, **kwargs: copy.deepcopy(protocol))
    return protocol


def test_source_bytes_and_git_blobs_match_without_granting_native_execution(tmp_path, monkeypatch):
    data = b"native_metadata = True\n"
    (tmp_path / "rules.py").write_bytes(data)
    (tmp_path / "config.yml").write_bytes(data)
    sha256 = hashlib.sha256(data).hexdigest()
    blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    _source_fixture(monkeypatch, [{"path": "rules.py", "sha256": sha256}], [
        {"source_path": "rules.py", "source_git_blob_sha1": blob,
         "config_path": "config.yml", "config_git_blob_sha1": blob}])
    report = inspect_sources("fixture.v1", {"fixture": tmp_path}, include_task_files=True)
    assert report["all_listed_files_match"] and not report["executable"]
    assert len(report["files"]) == 3
    assert {item["algorithm"] for item in report["files"]} == {"sha256", "git_blob_sha1"}
    (tmp_path / "rules.py").write_bytes(b"modified\n")
    changed = inspect_sources("fixture.v1", {"fixture": tmp_path}, include_task_files=True)
    assert Counter(item["status"] for item in changed["files"]) == {"mismatch": 2, "matched": 1}
    assert not changed["all_listed_files_match"] and not changed["executable"]


def test_source_missing_roots_files_large_inputs_and_symlink_escape_stay_visible(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    (root / "large.py").write_bytes(b"x" * 9)
    (tmp_path / "outside.py").write_bytes(b"private\n")
    (root / "escape.py").symlink_to(tmp_path / "outside.py")
    records = [{"path": name, "sha256": "0" * 64} for name in ("missing.py", "large.py", "escape.py")]
    _source_fixture(monkeypatch, records)
    monkeypatch.setattr(catalog, "MAX_SOURCE_BYTES", 8)
    missing = inspect_sources("fixture.v1", {})
    assert {item["status"] for item in missing["files"]} == {"missing_root"}
    report = inspect_sources("fixture.v1", {"fixture": root})
    assert {item["path"]: item["status"] for item in report["files"]} == {
        "missing.py": "missing_file", "large.py": "too_large", "escape.py": "outside_root"}
    assert all(item["actual"] is None for item in report["files"])
    assert not report["all_listed_files_match"] and not report["executable"]
    with pytest.raises(ProtocolError, match="Unknown protocol source root"):
        inspect_sources("fixture.v1", {"unexpected": root})


def test_source_symlink_loop_is_unreadable_without_hiding_later_matching_file(tmp_path, monkeypatch):
    data = b"known source bytes\n"
    expected = hashlib.sha256(data).hexdigest()
    (tmp_path / "loop.py").symlink_to("loop.py")
    (tmp_path / "valid.py").write_bytes(data)
    _source_fixture(monkeypatch, [{"path": "loop.py", "sha256": expected},
                                 {"path": "valid.py", "sha256": expected}])
    report = inspect_sources("fixture.v1", {"fixture": tmp_path})
    assert [(item["path"], item["status"]) for item in report["files"]] == [
        ("loop.py", "unreadable"), ("valid.py", "matched")]
    assert report["files"][0]["actual"] is None
    assert report["files"][1]["actual"] == expected
    assert not report["all_listed_files_match"] and not report["executable"]


@pytest.mark.parametrize("path", ["../outside.py", "/outside.py", "dir/../outside.py", "dir\\outside.py"])
def test_source_evidence_cannot_request_paths_outside_its_binding(path, tmp_path, monkeypatch):
    _source_fixture(monkeypatch, [{"path": path, "sha256": "0" * 64}])
    with pytest.raises(ProtocolError):
        inspect_sources("fixture.v1", {"fixture": tmp_path})
