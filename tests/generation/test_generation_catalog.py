"""Generation publication cannot inherit an environment-smoke-test status."""
from copy import deepcopy
import subprocess
import pytest

from local_platform.generation import catalog


@pytest.fixture(autouse=True)
def independent_assets(monkeypatch, tmp_path):
    from local_platform.runners import robotwin, maniskill
    from local_platform.generation import native_maniskill_assets
    from local_platform.generation import robotwin_generation_assets
    monkeypatch.setattr(robotwin_generation_assets, "asset_identity", lambda *args: {"fixture": "robotwin-assets"})
    monkeypatch.setattr(native_maniskill_assets, "asset_identity", lambda *args, **kwargs: {"fixture": "panda-assets"})
    monkeypatch.setattr(robotwin, "source_identity", lambda source: {"assets": {"revision": "fixed"}})
    monkeypatch.setattr(robotwin, "asset_reason", lambda *args: "")
    monkeypatch.setattr(maniskill, "missing_assets", lambda *args: [])
    monkeypatch.setattr(catalog, "runtime_root", lambda: tmp_path)


def ready_runtime(*args):
    return {"python": "/fixed/python", "python_version": "3.12.0", "versions": {"numpy": "2.2.6"},
            "source_path": "/fixed/source", "maniskill_package_asset_root": "/fixed/package/assets", "available": True, "reason": ""}


def test_installed_expert_is_not_published_without_real_generation_evidence(monkeypatch):
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    result = catalog.get_catalog()
    assert result["items"] and not any(item["available"] for item in result["items"])
    assert all(item["validation_status"] == ("dependencies_checked" if item["dependencies_ready"] else "missing_inputs")
               for item in result["items"])
    assert any(item["dependencies_ready"] for item in result["items"])
    assert all(row["validated_script_tasks"] == 0 for row in result["coverage"])


def test_exact_recipe_runtime_and_code_evidence_required(monkeypatch):
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    item = catalog.get_catalog()["items"][0]
    evidence = {item["id"]: {"status": "passed", "identity_sha256": item["identity_sha256"], "accepted_episodes": 20}}
    monkeypatch.setattr(catalog, "_evidence", lambda: evidence)
    assert catalog.get_catalog()["items"][0]["available"]
    changed = deepcopy(ready_runtime())
    changed["versions"]["numpy"] = "2.3.0"
    monkeypatch.setattr(catalog, "_runtime", lambda *args: changed)
    assert not catalog.get_catalog()["items"][0]["available"]


def test_new_formal_policy_requires_ten_without_revoking_legacy_evidence(monkeypatch):
    from local_platform.generation.acceptance import FORMAL_POLICY
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    evidence = {}
    monkeypatch.setattr(catalog, "_evidence", lambda: evidence)
    item = catalog.get_catalog()["items"][0]
    entry = {"status": "passed", "identity_sha256": item["identity_sha256"], "accepted_episodes": 1}
    evidence[item["id"]] = entry
    assert catalog.get_catalog()["items"][0]["available"]
    entry.update(acceptance_policy=FORMAL_POLICY, accepted_episodes=9)
    assert not catalog.get_catalog()["items"][0]["available"]
    entry["accepted_episodes"] = 10
    assert catalog.get_catalog()["items"][0]["available"]
    entry["acceptance_policy"] = "unknown-policy"
    assert not catalog.get_catalog()["items"][0]["available"]
    entry.pop("acceptance_policy")
    entry["validation_scope"] = "diagnostic"
    assert not catalog.get_catalog()["items"][0]["available"]


def test_positive_partial_admission_keeps_identity_and_runtime_guards(monkeypatch):
    from local_platform.generation.acceptance import admission_evidence_fields
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    evidence = {}
    monkeypatch.setattr(catalog, "_evidence", lambda: evidence)
    item = catalog.get_catalog()["items"][0]
    evidence[item['id']] = dict(identity_sha256=item['identity_sha256'], accepted_episodes=6,
        **admission_evidence_fields(6, shortfall_reason='candidate_budget'))
    actual = catalog.get_catalog()['items'][0]
    assert actual['available'] and actual['validation_status'] == 'validated_partial'
    assert actual['validation_accepted_episodes'] == 6 and actual['validation_target_episodes'] == 10
    assert actual['validation_quantity_shortfall'] is True
    evidence[item['id']]['identity_sha256'] = 'different'
    assert not catalog.get_catalog()['items'][0]['available']
    evidence[item['id']]['identity_sha256'] = item['identity_sha256']
    monkeypatch.setattr(catalog, '_runtime', lambda *a: {**ready_runtime(), 'available': False, 'reason': 'missing assets'})
    assert not catalog.get_catalog()['items'][0]['available']


def test_unreadable_robotwin_checkout_does_not_abort_catalog(monkeypatch):
    from local_platform.runners import robotwin
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    def broken_checkout(source_path):
        raise subprocess.CalledProcessError(128, ["git", "-C", source_path, "rev-parse", "HEAD"])
    monkeypatch.setattr(robotwin, "source_identity", broken_checkout)
    result = catalog.get_catalog()
    blocked = [item for item in result["items"] if item["benchmark_id"] == "robotwin" and item["backend_id"] == "sapien"]
    assert blocked and all(not item["available"] and "non-zero exit status 128" in item["reason"] for item in blocked)
    assert any(item["benchmark_id"] == "maniskill" for item in result["items"])


def test_cross_engine_synthesis_is_absent_and_old_providers_fail_closed(monkeypatch):
    from local_platform.generation.provider_registry import load_provider
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    items = catalog.get_catalog()["items"]
    assert all(item.get("task_variant") not in {"native_asset_port.v1", "native_asset_dataset_replay.v1"} for item in items)
    for provider in ("maniskill_native_port_mujoco", "maniskill_native_port_isaacsim",
                     "robotwin_native_port_mujoco", "robotwin_native_port_isaacsim"):
        with pytest.raises(ValueError, match="not registered"):
            load_provider(provider)


def test_custom_native_augmentation_and_geometry_expert_are_retired(monkeypatch):
    from local_platform.generation.provider_registry import load_provider
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    items = catalog.get_catalog()["items"]
    retained = [item for item in items if item["method"] == "DEMO_AUGMENT" and item["benchmark_id"] != "portable"]
    assert len(retained) == 120
    assert len({item['task_id'] for item in retained}) == 60
    assert all(item["provider"].startswith("robocasa_mimicgen") and item["source_kind"] == "official" for item in retained)
    for provider in ("maniskill_native_augmentation", "robotwin_native_augmentation", "maniskill_ycb_geometry"):
        assert not any(item["provider"] == provider for item in items)
        with pytest.raises(ValueError, match="not registered"):
            load_provider(provider)


def test_missing_runtime_stays_blocked_with_evidence(monkeypatch):
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    item = catalog.get_catalog()["items"][0]
    monkeypatch.setattr(catalog, "_evidence", lambda: {item["id"]: {"status": "passed", "identity_sha256": item["identity_sha256"], "accepted_episodes": 1}})
    monkeypatch.setattr(catalog, "_runtime", lambda *args: {**ready_runtime(), "available": False, "reason": "missing assets"})
    actual = catalog.get_catalog()["items"][0]
    assert not actual["available"] and actual["reason"] == "missing assets"


def test_robot_and_backend_scope_is_explicit(monkeypatch):
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    items = catalog.get_catalog()["items"]
    by_task = {item["task_id"]: item for item in items if item["provider"] == "maniskill_motionplanning"}
    assert by_task["DrawTriangle-v1"]["robot_id"] == "panda_stick"
    assert by_task["StackCube-v1"]["robot_id"] == "panda_wristcam"
    assert not any(item["benchmark_id"] == "portable" for item in items)


@pytest.mark.parametrize("source_failure", ["missing", "not_git", "timeout"])
def test_unreadable_libero_source_blocks_only_its_recipes(monkeypatch, tmp_path, source_failure):
    from local_platform.generation import source_replay, libero_registry_sources, libero_software_renderer
    from local_platform.generation.source_replay_libero_suites import source as libero_suite_sources
    from local_platform.runners import libero
    native_source = tmp_path / "native-source"
    if source_failure != "missing":
        native_source.mkdir()
    # Basetemp may be inside this checkout; the intentionally non-Git fixture
    # must not discover the enclosing project's .git file.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setattr(catalog, "_runtime", lambda *args: {**ready_runtime(), "source_path": str(native_source)})
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    # The official data are prepared, so catalog must also probe the native
    # checkout. Missing/not_git cases use the real git identity implementation.
    monkeypatch.setattr(source_replay, "source_identity", lambda *args, **kwargs: {"episodes": [{"key": "demo_0"}]})
    monkeypatch.setattr(libero_suite_sources, "source_identity", lambda *args, **kwargs: {"episodes": [{"key": "demo_0"}]})
    monkeypatch.setattr(libero_registry_sources, "source_identity", lambda *args, **kwargs: {"episodes": [{"key": "demo_0"}]})
    monkeypatch.setattr(libero_software_renderer, "identity", lambda: {"required_renderer": "llvmpipe"})
    if source_failure == "timeout":
        def timed_out(source_path):
            raise subprocess.TimeoutExpired(["git", "-C", source_path, "rev-parse", "HEAD"], 30)
        monkeypatch.setattr(libero, "source_identity", timed_out)
    result = catalog.get_catalog()
    unavailable = [item for item in result["items"] if item["benchmark_id"] == "libero"]
    assert unavailable
    assert all(not item["available"] and str(native_source) in item["reason"] for item in unavailable)
    working = result["items"][0]
    monkeypatch.setattr(catalog, "_evidence", lambda: {working["id"]: {
        "status": "passed", "identity_sha256": working["identity_sha256"], "accepted_episodes": 1}})
    assert catalog.get_catalog()["items"][0]["available"]


def prepared_libero_sources(monkeypatch):
    from local_platform.generation import source_replay, libero_registry_sources, libero_software_renderer
    from local_platform.generation.source_replay_libero_suites import source as libero_suite_sources
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    monkeypatch.setattr(source_replay, "source_identity", lambda *args, **kwargs: {"episodes": [{"key": "demo_0"}]})
    monkeypatch.setattr(libero_suite_sources, "source_identity", lambda *args, **kwargs: {"episodes": [{"key": "demo_0"}]})
    monkeypatch.setattr(libero_registry_sources, "source_identity", lambda *args, **kwargs: {"episodes": [{"key": "demo_0"}]})
    monkeypatch.setattr(libero_software_renderer, "identity", lambda: {"required_renderer": "llvmpipe"})


def test_libero_native_assets_are_read_once_per_catalog_request(monkeypatch):
    from local_platform.runners import libero
    prepared_libero_sources(monkeypatch)
    calls = []
    def current_identity(path):
        calls.append(path)
        return {"revision": "fixed", "assets": {"sha256": "current-" + str(len(calls))}}
    monkeypatch.setattr(libero, "source_identity", current_identity)
    first = [r for r in catalog.get_catalog()["items"] if r["benchmark_id"] == "libero"]
    assert len(first) == 130 and calls == ["/fixed/source"]
    assert all(r["execution"]["libero_source_identity"]["assets"]["sha256"] == "current-1" for r in first)
    first[0]["execution"]["libero_source_identity"]["assets"]["sha256"] = "caller mutation"
    assert first[1]["execution"]["libero_source_identity"]["assets"]["sha256"] == "current-1"
    second = [r for r in catalog.get_catalog(refresh=True)["items"] if r["benchmark_id"] == "libero"]
    assert calls == ["/fixed/source", "/fixed/source"]
    assert all(r["execution"]["libero_source_identity"]["assets"]["sha256"] == "current-2" for r in second)
    assert first[1]["identity_sha256"] != second[1]["identity_sha256"]


def test_shared_reads_distinguish_arguments_and_runtime_bindings(monkeypatch):
    from local_platform.generation.catalog_reads import CatalogReads
    from local_platform.runners import libero
    calls = []
    def current_identity(path):
        calls.append(path)
        return {"source_path": path, "read": len(calls)}
    monkeypatch.setattr(libero, "source_identity", current_identity)
    declaration = {"groups": [{"steps": [{"field": "libero_source_identity", "read": "runners.libero:source_identity",
                                          "arguments": ["execution.source_path"], "shared": True}]}]}
    reads = CatalogReads("/runtime")
    def read(path, binding):
        execution = {"source_path": path}
        assert reads.apply(declaration, {}, execution, binding) == ""
        return execution["libero_source_identity"]
    first = read("/source/a", ready_runtime())
    assert read("/source/a", deepcopy(ready_runtime())) == first
    first["read"] = "caller mutation"
    assert read("/source/a", ready_runtime())["read"] == 1
    other_path = read("/source/b", ready_runtime())
    other_runtime = read("/source/a", {**ready_runtime(), "python": "/other/python"})
    assert [other_path["read"], other_runtime["read"]] == [2, 3]
    assert calls == ["/source/a", "/source/b", "/source/a"]


def test_failed_libero_request_blocks_all_tasks_and_recovers_next_request(monkeypatch):
    from local_platform.runners import libero
    prepared_libero_sources(monkeypatch)
    calls = []
    def failing_once(path):
        calls.append(path)
        if len(calls) == 1:
            raise ValueError("native asset changed")
        return {"assets": {"sha256": "repaired"}}
    monkeypatch.setattr(libero, "source_identity", failing_once)
    first = catalog.get_catalog()["items"]
    blocked = [r for r in first if r["benchmark_id"] == "libero"]
    assert len(blocked) == 130 and calls == ["/fixed/source"]
    assert all(not r["available"] and r["reason"] == "native asset changed" for r in blocked)
    assert any(r["benchmark_id"] != "libero" for r in first)
    repaired = [r for r in catalog.get_catalog()["items"] if r["benchmark_id"] == "libero"]
    assert calls == ["/fixed/source", "/fixed/source"]
    assert all(r["execution"]["libero_source_identity"]["assets"]["sha256"] == "repaired" for r in repaired)
    # A repaired dependency still requires separate matching execution evidence.
    assert all(not r["available"] and r["reason"] != "native asset changed" for r in repaired)


def test_official_maniskill_and_libero_sources_are_fresh_each_request(monkeypatch):
    from local_platform.generation import source_replay, libero_registry_sources
    from local_platform.generation import maniskill_public_sources
    from local_platform.generation.source_replay_libero_suites import source as libero_suite_sources
    from local_platform.generation.source_replay_pokecube_joint import source as pokecube_joint_source
    from local_platform.generation.source_replay_pokecube_pose import source as pokecube_pose_source
    from local_platform.generation.source_replay_rollball_pose import source as rollball_pose_source
    from local_platform.generation.source_replay_pusht_pose import source as pusht_pose_source
    from local_platform.generation.source_replay_pusht_pos import source as pusht_pos_source
    from local_platform.generation.source_replay_pullcube_pose import source as pullcube_pose_source
    from local_platform.generation.source_replay_pullcube_pos import source as pullcube_pos_source
    from local_platform.generation.source_replay_pullcube_joint import source as pullcube_joint_source
    from local_platform.generation.source_replay_pushcube_pos import source as pushcube_pos_source
    from local_platform.generation.source_replay_pushcube_joint import source as pushcube_joint_source
    from local_platform.generation.source_replay_liftpeg_joint import source as liftpeg_joint_source
    from local_platform.generation.source_replay_pushcube_pose import source as pushcube_pose_source
    monkeypatch.setattr(catalog, '_runtime', ready_runtime)
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    calls = []
    def current_bytes(source_id, root, *, fresh=False):
        calls.append((source_id, fresh))
        if not fresh:
            raise AssertionError('catalog must not reuse a stat-keyed source hash')
        raise ValueError('current source bytes differ')
    monkeypatch.setattr(source_replay, 'source_identity', current_bytes)
    monkeypatch.setattr(maniskill_public_sources, 'source_identity', current_bytes)
    monkeypatch.setattr(pokecube_joint_source, 'source_identity', current_bytes)
    monkeypatch.setattr(pokecube_pose_source, 'source_identity', current_bytes)
    monkeypatch.setattr(rollball_pose_source, 'source_identity', current_bytes)
    monkeypatch.setattr(pusht_pose_source, 'source_identity', current_bytes)
    monkeypatch.setattr(pusht_pos_source, 'source_identity', current_bytes)
    monkeypatch.setattr(pullcube_pose_source, 'source_identity', current_bytes)
    monkeypatch.setattr(pullcube_pos_source, 'source_identity', current_bytes)
    monkeypatch.setattr(pullcube_joint_source, 'source_identity', current_bytes)
    monkeypatch.setattr(pushcube_pos_source, 'source_identity', current_bytes)
    monkeypatch.setattr(pushcube_joint_source, 'source_identity', current_bytes)
    monkeypatch.setattr(liftpeg_joint_source, 'source_identity', current_bytes)
    monkeypatch.setattr(pushcube_pose_source, 'source_identity', current_bytes)
    monkeypatch.setattr(libero_suite_sources, 'source_identity', current_bytes)
    monkeypatch.setattr(libero_registry_sources, 'source_identity', current_bytes)
    first = catalog.get_catalog()['items']
    selected = [v for v in first if v['method'] == 'SOURCE_REPLAY' and v['benchmark_id'] in {'maniskill', 'libero'}]
    assert selected and all(not v['available'] and 'current source bytes differ' in v['reason'] for v in selected)
    # The raw and converted presets can share a source check within this
    # catalog read. The next catalog request must hash the bytes again.
    public = [v for v in selected if v['provider'] == 'maniskill_public_replay']
    expected = len(selected) - len(public) + len({v['official_source_id'] for v in public})
    assert len(calls) == expected and all(fresh for _, fresh in calls)
    catalog.get_catalog()
    assert len(calls) == 2 * expected and all(fresh for _, fresh in calls)


def test_selected_recipes_match_full_objects_and_keep_catalog_order(monkeypatch):
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    complete = catalog.get_catalog(refresh=True)
    ids = [item["id"] for item in complete["items"]]
    assert catalog.get_catalog(recipe_ids=list(reversed(ids)), refresh=True) == complete
    chosen = [ids[-1], ids[0], ids[0]]
    selected = catalog.get_catalog(recipe_ids=chosen, refresh=True)
    assert selected["items"] == [item for item in complete["items"] if item["id"] in chosen]


def test_selection_does_not_probe_unrelated_runtime_provider_or_source(monkeypatch):
    from local_platform.generation import source_replay, robocasa_sources, robocasa_registry_sources
    from local_platform.generation.source_replay_libero_suites import source as libero_suite_sources
    from local_platform.runners import robotwin
    runtime_calls, provider_calls = [], []
    def runtime(config, runtime_id, packages, source_benchmark):
        runtime_calls.append(runtime_id)
        assert runtime_id == "generation-maniskill"
        return ready_runtime()
    original_identity = catalog.code_identity
    def identity(provider):
        provider_calls.append(provider)
        assert provider == "maniskill_motionplanning"
        return original_identity(provider)
    def forbidden(*args, **kwargs):
        raise AssertionError("Selected ManiSkill recipe must not read another native dependency")
    monkeypatch.setattr(catalog, "_runtime", runtime)
    monkeypatch.setattr(catalog, "code_identity", identity)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    for module in (source_replay, libero_suite_sources, robocasa_sources, robocasa_registry_sources):
        monkeypatch.setattr(module, "source_identity", forbidden)
    monkeypatch.setattr(robotwin, "source_identity", forbidden)
    recipe_id = "maniskill.PushCube-v1.script.v1"
    result = catalog.get_catalog(recipe_ids=[recipe_id], refresh=True)
    assert [item["id"] for item in result["items"]] == [recipe_id]
    assert runtime_calls == ["generation-maniskill"] and provider_calls == ["maniskill_motionplanning"]
    assert not result["items"][0]["available"]  # Selection is not admission.


@pytest.mark.parametrize("selected", [[], ["missing.recipe"], ["../recipe"]])
def test_empty_or_unknown_selection_never_probes_runtime(monkeypatch, selected):
    def forbidden(*args):
        raise AssertionError("No selected registered recipe needs a runtime")
    monkeypatch.setattr(catalog, "_runtime", forbidden)
    if selected:
        with pytest.raises(ValueError, match="Unknown generation recipe"):
            catalog.get_catalog(recipe_ids=selected)
    else:
        assert catalog.get_catalog(recipe_ids=selected)["items"] == []


@pytest.mark.parametrize("selected", ["portable.panda_push_cube.mujoco.script_planner.v1", 1, [None], [""]])
def test_invalid_recipe_selection_is_explicit(selected):
    with pytest.raises(ValueError, match="recipe_ids"):
        catalog.get_catalog(recipe_ids=selected)


def test_validation_readiness_requires_assets_and_does_not_depend_on_admission(monkeypatch):
    from local_platform.runners import maniskill
    monkeypatch.setattr(catalog, '_runtime', ready_runtime)
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    recipe_id = next(recipe['id'] for recipe, _ in catalog.recipe_definitions()
                     if recipe['provider'] == 'maniskill_motionplanning' and recipe['task_id'] == 'PickCube-v1')
    ready = catalog.resolve_recipe({}, recipe_id)
    assert ready['dependencies_ready'] and not ready['available']
    assert ready['dependency_reason'] == ''
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: ['native-shape'])
    missing = catalog.resolve_recipe({}, recipe_id)
    assert not missing['dependencies_ready'] and not missing['available']
    assert missing['validation_status'] == 'missing_inputs'
    assert 'native-shape' in missing['dependency_reason']
