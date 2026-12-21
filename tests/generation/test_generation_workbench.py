"""Discovery metadata fixtures never confer native execution qualification."""
from copy import deepcopy
import json
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.generation_control import workbench
from local_platform.generation_control.display import DurableCatalogDisplay
from local_platform.resources.service import ResourceService


def recipe(identifier, method, *, benchmark="unit", task="task-a", **kwargs):
    return {"id": identifier, "method": method, "benchmark_id": benchmark, "task_id": task,
            "name": identifier, "available": True, "backend_id": "synthetic", **kwargs}


class Display:
    def __init__(self):
        self._lock = threading.Lock()
        self.value = {"items": [], "catalog_status": {"state": "ready", "checked_at": "2026-11-02T00:00:00Z",
            "error": None, "refreshing": False, "cached": False, "stale": False}}

    def _snapshot(self):
        return deepcopy(self.value)

    def read(self, **kwargs):
        raise AssertionError("Discovery must never trigger a catalog read/refresh")


def tasks():
    return [workbench.task_row("unit", "task-a", "Task Alpha"), workbench.task_row("unit", "task-b", "Task Beta")], [
        {"id": "unit", "name": "Synthetic fixture", "total_tasks": 2, "deferred": False}]


@pytest.fixture
def setup(tmp_path):
    resources = ResourceService(tmp_path)
    with resources.repository.transaction():
        resources.repository.db.execute("CREATE TABLE composed_task_instances (version_id TEXT PRIMARY KEY,content_sha256 TEXT NOT NULL,snapshot_sha256 TEXT NOT NULL)")
    display = Display()
    generation = SimpleNamespace(display=display)
    models = SimpleNamespace(items=[], list=lambda: deepcopy(models.items))
    sources = SimpleNamespace(items=[], list=lambda: {"items": deepcopy(sources.items)})
    service = workbench.GenerationWorkbench(generation, task_loader=tasks)
    app = FastAPI()
    workbench.mount_generation_workbench_api(app, service)
    with TestClient(app) as client:
        yield service, client, resources, display, models, sources
    resources.close()


def groups(row):
    return {item["id"]: item["operations"] for item in row["routes"]}


def test_ppo_is_expert_not_real_vla_and_replay_is_not_new_data(setup):
    service, client, _, display, _, _ = setup
    display.value["items"] = [recipe("ppo", "POLICY_ROLLOUT"), recipe("replay", "SOURCE_REPLAY")]
    result = client.get('/api/generation-capabilities').json()
    assert result["read_only"] and not result["execution_authority"]
    row = groups(result["items"][0])
    assert tuple(row) == workbench.ROUTES
    assert row["expert"][0]["implementation_kind"] == "expert_policy"
    assert row["expert"][0]["official_support"] == "unknown"
    assert set(row) == {"expert", "replay", "augmentation"}
    replay = next(item for item in row["replay"] if item["kind"] == "replay")
    assert replay["entrypoint"] == {"kind": "recipe", "recipe_id": "replay"}
    assert not replay["creates_new_demonstration"]


@pytest.mark.parametrize("identifier,benchmark,preset", [
    ("portable.panda.mujoco.demo_augment.v1", "portable", "object_xy"),
    ("maniskill.PushCube-v1.augment.v1", "maniskill", "source_object_goal_xy"),
    ("robotwin.stack_blocks_two.clean.augment.v1", "robotwin", "native"),
    ("maniskill.PushCube-v1.mujoco.port.v1", "maniskill", "native_initial_state_support"),
])
def test_legacy_custom_augmentation_and_ports_are_not_official_claims(setup, identifier, benchmark, preset):
    service, _, _, display, _, _ = setup
    method = "SCRIPT_PLANNER" if ".port." in identifier else "DEMO_AUGMENT"
    display.value["items"] = [recipe(identifier, method, benchmark=benchmark, sampling_preset=preset, source_kind="official")]
    result = service.read()
    assert not any(item['id'] == 'recipe:' + identifier for row in result['items']
                   for group in row['routes'] for item in group['operations'])


def test_real_frozen_denominators_include_all_42_robodojo_tasks(setup):
    service, _, _, _, _, _ = setup
    service.task_loader = workbench.metadata_catalog
    result = service.read(benchmark_id="robodojo", page_size=100)
    benchmark = next(item for item in result["benchmarks"] if item["id"] == "robodojo")
    assert result["total"] == benchmark["total_tasks"] == 42
    assert benchmark["protocol_configurations"] == 54 and benchmark["protocol_cases"] == 6300
    assert all(item["status"] == "unknown" and item["entrypoint"] is None
               for row in result["items"] for group in row["routes"] for item in group["operations"])
    assert not benchmark["deferred"]
    assert service.read(benchmark_id="robodojo", route="expert")["total"] == 0


@pytest.mark.parametrize("restored", [False, True])
def test_missing_or_restored_scope_does_not_grant_execution(setup, tmp_path, restored):
    service = setup[0]
    service.task_loader = workbench.metadata_catalog
    path = tmp_path / "scope.json"
    if restored:
        path.write_text(json.dumps({"schema_version": "generation-workbench-scope.v1", "decisions": [
            {"benchmark_id": "robodojo", "state": "active", "decided_on": "2026-11-03", "reason": "Synthetic fixture resume"}]}))
    service.scope_loader = lambda: workbench.scope_decisions(path)
    result = service.read(benchmark_id="robodojo", page_size=100)
    assert result["total"] == 42
    assert not next(item for item in result["benchmarks"] if item["id"] == "robodojo")["deferred"]
    assert all(item["status"] == "unknown" and item["entrypoint"] is None
               for row in result["items"] for group in row["routes"] for item in group["operations"])


@pytest.mark.parametrize("status", [
    {"state": "loading", "stale": True, "refreshing": False},
    {"state": "error", "error": "synthetic catalog failure", "stale": True, "cached": True},
    {"state": "ready", "stale": True, "refreshing": True},
])
def test_existing_snapshot_stale_error_and_refresh_state_preserved(setup, status):
    service, _, _, display, _, _ = setup
    display.value["catalog_status"].update(status)
    display.value["items"] = [recipe("old-recipe", "SCRIPT_PLANNER")]
    result = service.read()
    assert result["catalog_status"] == display.value["catalog_status"]
    assert "历史目录快照" in groups(result["items"][0])["expert"][0]["reason"]


def test_peeking_real_display_never_refreshes_or_reads_storage(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Metadata GET may not invoke loader/context/storage")
    display = DurableCatalogDisplay(forbidden, forbidden, tmp_path / "cache")
    monkeypatch.setattr(display._store, "read", forbidden)
    monkeypatch.setattr(display._store, "write", forbidden)
    result = workbench.peek_catalog(SimpleNamespace(display=display))
    assert result["items"] == [] and result["catalog_status"]["state"] == "loading"
    assert not result["catalog_status"]["refreshing"]
    assert not list(tmp_path.rglob("*.json"))
    display.close()


def test_filters_pagination_and_unknown_routes_do_not_change_denominators(setup):
    service, client, _, display, _, _ = setup
    display.value["items"] = [recipe("expert", "SCRIPT_PLANNER")]
    assert client.get('/api/generation-capabilities', params={"q": "ALPHA"}).json()["total"] == 1
    result = client.get('/api/generation-capabilities', params={"page": 2, "page_size": 1}).json()
    assert result["items"][0]["task_id"] == "task-b" and result["total"] == 2
    assert result["benchmarks"][0]["total_tasks"] == 2
    assert service.read(route="expert")["total"] == 1
    assert service.read(task_id="absent")["total"] == 0
    assert service.read(page=100)["items"] == []


@pytest.mark.parametrize("params", [
    {"page": 0}, {"page": -1}, {"page": "bad"}, {"page_size": 101}, {"page_size": 0},
    {"route": "execute"}, {"route": "model"}, {"route": "data"}, {"benchmark_id": "absent"}, {"q": "x" * 241}, {"q": "bad\nfilter"},
])
def test_api_rejects_invalid_filters(setup, params):
    assert setup[1].get('/api/generation-capabilities', params=params).status_code == 422


def test_get_is_read_only_and_does_not_accept_mutating_methods(setup):
    _, client, resources, _, _, _ = setup
    before = list(resources.repository.db.iterdump())
    for _ in range(3):
        assert client.get('/api/generation-capabilities').status_code == 200
    assert client.post('/api/generation-capabilities', json={"execute": True}).status_code == 405
    assert list(resources.repository.db.iterdump()) == before


def test_metadata_errors_do_not_hide_other_routes(setup):
    service, _, _, display, models, _ = setup
    display.value["items"] = [recipe("expert", "SCRIPT_PLANNER")]
    def broken():
        raise ValueError("synthetic scope metadata failure")
    service.scope_loader = broken
    result = service.read()
    assert result["metadata_errors"] == [{"source": "scope", "error": "synthetic scope metadata failure"}]
    assert groups(result["items"][0])["expert"][0]["status"] == "available"


@pytest.mark.parametrize("projected", [False, True])
def test_official_and_current_verification_are_separate_recipe_facts(setup, projected):
    from local_platform.generation_control.capabilities import declared_recipes
    service, _, _, display, _, _ = setup
    declared = deepcopy(declared_recipes()[0])
    declared.update(available=True, identity_sha256='a'*64, validation_evidence={
        'identity_sha256':'a'*64, 'status':'passed', 'accepted_episodes':1})
    from local_platform.generation_control.display import projection
    display.value['items'] = projection({'items': [declared]})['items'] if projected else [declared]
    result = service.read(task_id=declared['task_id'])
    item = groups(result['items'][0])['expert'][0]
    assert item['official_support'] == 'documented'
    assert item['platform_integrated'] and item['current_verification'] == 'verified'
    display.value['catalog_status']['stale'] = True
    item = groups(service.read(task_id=declared['task_id'])['items'][0])['expert'][0]
    assert item['official_support'] == 'documented' and item['current_verification'] == 'stale'


@pytest.mark.parametrize("another_preparing", [False, True])
def test_published_index_uses_current_evidence_instead_of_local_display(setup, monkeypatch, another_preparing):
    from local_platform.generation.acceptance import NATIVE_POLICY
    from local_platform.generation_control import releases, service as control
    from local_platform.generation_control.capabilities import declared_recipes
    from local_platform.read_cache import ReadCache

    work, client, _, display, _, _ = setup
    declared = deepcopy(declared_recipes()[0])
    profile = SimpleNamespace(image='test.invalid/worker@sha256:' + 'c' * 64, sha256='b' * 64)
    target, key = 'd' * 64, declared['id']
    old = dict(declared, identity_sha256='a' * 64, validation_status='validated',
               validation_accepted_episodes=99, validation_target_episodes=99,
               validation_note='obsolete', validation_quantity_shortfall=False,
               validation_evidence_verified=True, execution={'path': 'private-input'})
    display.value['items'] = [dict(old, available=True, validation_evidence={
        'identity_sha256': 'a' * 64, 'status': 'passed', 'accepted_episodes': 99})]
    obj = object.__new__(releases.GenerationReleases)
    obj.catalog_cache = ReadCache(max_entries=2)
    definitions = [(declared, None)]
    if another_preparing:
        definitions.append((dict(declared, id="another", task_id="pending"), None))
    obj.config = SimpleNamespace(generation_publication={'recipes': {d["id"]: 'v1' for d, _ in definitions}})
    work.generation.releases = obj
    calls, now = [], [1]
    monkeypatch.setattr(releases, 'monotonic', lambda: now[0])
    monkeypatch.setattr(releases, 'recipe_definitions', lambda: definitions)

    def evidence(service, identifier, identity, *, release_target):
        assert identifier == key and release_target == target
        if now[0] != 61:
            return {}
        return dict(identity_sha256=identity, acceptance_policy=NATIVE_POLICY, validation_scope='native_workbench',
                    status='accepted_partial', native_execution_performed=True, accepted_episodes=1,
                    minimum_successful_episodes=1, target_episodes=2, target_reached=False,
                    quantity_shortfall=dict(actual=1, target=2, reason='fixture'), state_observation='obs__policy_state',
                    export=dict(verification=dict(verified=True, lerobot_version='0.4.4', episodes=1, frames=8,
                                                  camera_keys=[], export_code_sha256='1' * 64)))

    def resolve(identifier, *, admission):
        if identifier == 'another':
            raise releases.PreparingRelease('v1')
        assert identifier == key and not admission
        calls.append(now[0])
        result = dict(recipe=dict(old, dependencies_ready=True),
                      cluster=dict(image_digest=profile.image, profile_sha256=profile.sha256),
                      worker_code_sha256='f' * 64, generation_release=dict(target=target))
        row = control.GenerationService.bind_result(work.generation, key, 'generation', profile, result,
                                                    dict(attempt_id='test', result_sha256='3' * 64))
        row['cluster']['generation_release'] = result['generation_release']
        return row

    monkeypatch.setattr(obj, 'resolve', resolve)
    monkeypatch.setattr(control, 'service_evidence', evidence)
    for minute, verified in ((1, False), (61, True), (121, False)):
        now[0] = minute
        response = client.get('/api/generation-capabilities', params={'task_id': declared['task_id']})
        assert response.status_code == 200
        value = response.json()
        state = value['catalog_status']
        assert state.get('verification_scope') == 'PUBLISHED_INPUT_VERSION'
        assert state['state'] == 'ready' and state['refreshing'] is another_preparing
        entry = groups(value['items'][0])['expert'][0]
        assert entry['current_verification'] == ('verified' if verified else 'unverified')
        assert entry['validation_status'] == ('validated_partial' if verified else 'unverified')
        assert entry['requires_preflight'] is True
        public = obj.snapshot(None)
        assert public['catalog_status']['checked_at'] == state['checked_at']
        row = public['items'][0]
        if another_preparing:
            pending = public["items"][1]
            assert pending["preparation_state"] == "preparing" and not pending["available"]
        assert not {'cluster', 'execution', 'validation_evidence'} & row.keys()
        assert 'private-input' not in response.text and row['available'] is verified
        if verified:
            assert (row['validation_accepted_episodes'], row['validation_target_episodes']) == (1, 2)
            assert row['validation_quantity_shortfall'] is True and row['validation_note'] != 'obsolete'
        else:
            assert not {'validation_accepted_episodes', 'validation_target_episodes',
                        'validation_quantity_shortfall', 'validation_note'} & row.keys()
        assert obj.snapshot(public['catalog_revision'])['unchanged'] is True
        assert 'items' in workbench.peek_catalog(work.generation)
    assert calls == [1, 61, 121]
    assert old['validation_accepted_episodes'] == 99


def test_unreadable_publication_does_not_expose_storage_or_show_local_success(setup):
    work, _, _, display, _, _ = setup

    def unavailable(revision):
        raise OSError("private storage address")

    display.value["items"] = [recipe("local-only", "SCRIPT_PLANNER")]
    work.generation.releases = SimpleNamespace(snapshot=unavailable)
    value = work.read(task_id="task-a")
    assert value["catalog_status"]["state"] == "error"
    assert not value["catalog_status"]["refreshing"]
    assert "发布目录" in value["catalog_status"]["error"]
    assert "private storage" not in str(value) and "local-only" not in str(value)


def test_audit_error_keeps_tasks_but_does_not_invent_official_support(setup):
    service, _, _, display, _, _ = setup
    display.value['items'] = [recipe('test', 'SCRIPT_PLANNER')]
    def broken():
        raise ValueError('locked source version changed')
    service.audit_loader = broken
    result = service.read()
    assert result['total'] == 2 and result['native_methods'] == []
    assert result['metadata_errors'] == [{'source':'native_methods','error':'locked source version changed'}]
    assert groups(result['items'][0])['expert'][0]['official_support'] == 'unknown'


def test_declared_routes_remain_discoverable_without_a_runtime_snapshot(setup, monkeypatch):
    service, _, _, display, _, _ = setup
    service.task_loader = workbench.metadata_catalog
    display.value['catalog_status'].update(state='loading', checked_at=None, stale=True)
    def forbidden(*args, **kwargs):
        pytest.fail('Discovery must not probe a native runtime')
    from local_platform.generation import catalog
    monkeypatch.setattr(catalog, '_runtime', forbidden)
    result = service.read(benchmark_id='libero', route='replay')
    assert result['total'] == 130
    for row in result['items']:
        for item in groups(row)['replay']:
            assert item['status'] == 'blocked' and item['platform_integrated']
            assert item['official_support'] == 'documented'
            assert item['current_verification'] != 'verified'
            assert item['entrypoint']['kind'] == 'recipe'
