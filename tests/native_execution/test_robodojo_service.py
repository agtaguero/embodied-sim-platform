"""SQLite/HTTP/lifecycle fixtures; substitute native execution, never qualify it."""
from copy import deepcopy
import hashlib
from pathlib import Path
import threading

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
from local_platform.evaluation_protocols import expand_plan, get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.robodojo import service as module
from local_platform.robodojo.api import mount_robodojo_execution_api
from local_platform.robodojo.contract import execution_contract
from local_platform.robodojo.contracts import ASSET_REVISION, DEFAULT_PROTOCOL, PROTOCOL_ID, sealed
from local_platform.runs.manager import Manager


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    data = tmp_path / ".local-data"
    manager = Manager(data)
    plans = ProtocolPlanService(data)
    protocol = get_protocol(PROTOCOL_ID)
    plan = plans.create({"name": "Synthetic native service", "selection": {"protocol_id": PROTOCOL_ID,
        "expected_sha256": protocol["sha256"], "configuration_ids": ["stack_bowls"],
        "overrides": {"episodes": 1, "eval_seeds": [0]}}})
    source = tmp_path / ".runtimes/sources/robodojo-source"
    source.mkdir(parents=True)
    assets = tmp_path / ".runtimes/assets/robodojo" / ASSET_REVISION / "Assets"
    assets.mkdir(parents=True)
    (source / "Assets").symlink_to(assets)
    frozen = sealed({"asset_component": "assets-stack-bowls-seed0", "checkpoints": {str(seed): {"path": str(tmp_path / f"checkpoint-{seed}")} for seed in range(3)},
                     "layouts": {str(seed): {"stack_bowls": {"fixture_seed": seed}} for seed in range(3)}, "fixture_only": True})
    calls = []

    def freeze(project, **kwargs):
        calls.append(kwargs)
        if kwargs.get("model_id"):
            checkpoint = {"path": str(project / "checkpoint-2"), "model_id": kwargs["model_id"]}
            return sealed({**{key: item for key, item in frozen.items() if key != "sha256"}, "project_root": str(project), "model_id": kwargs["model_id"],
                           "checkpoints": {str(seed): checkpoint for seed in kwargs["seeds"]}})
        return deepcopy(frozen)

    monkeypatch.setattr(module, "freeze", freeze)
    raw = module.RoboDojoExecutionService(manager, plans, project=tmp_path)
    lifecycle, plans, wrapped = bind_evaluation_lifecycle(manager, plans, robodojo_execution=raw)
    service = wrapped['robodojo_execution']
    manager.register_run_handler("robodojo_native", service)
    app = FastAPI()
    mount_robodojo_execution_api(app, service)
    mount_evaluation_lifecycle_api(app, lifecycle)
    manager.compute_lock.start()
    yield manager, service, raw, plans, plan, frozen, calls, TestClient(app)
    manager.compute_lock.close()
    manager.store.db.close()


def create(fixture):
    _, service, _, _, plan, *_ = fixture
    return service.create({"plan_id": plan["id"], "asset_component": "assets-stack-bowls-seed0"}, "fixture-create")


def test_contract_keeps_native_settings_and_marks_reduced_scope():
    plan = expand_plan(PROTOCOL_ID, configuration_ids=["stack_bowls"], overrides={"eval_seeds": [0], "episodes": 1})
    contract = execution_contract(plan)
    assert contract["streams"][0]["requested_cases"] == 1
    assert contract["streams"][0]["native_cases"] == 25
    assert contract["streams"][0]["max_steps"] == 800
    assert contract["streams"][0]["budget_kind"] == "custom"
    assert not contract["official_score_available"]


@pytest.mark.parametrize("overrides", [{"eval_seeds": [3]}, {"eval_seeds": [0], "max_steps": 5},
                                      {"eval_seeds": [0], "episodes": 26}])
def test_contract_rejects_unmatched_checkpoint_or_changed_native_rules(overrides):
    with pytest.raises(ValueError):
        execution_contract(expand_plan(PROTOCOL_ID, configuration_ids=["stack_bowls"], overrides=overrides))


def test_create_is_idempotent_and_get_never_repeats_preflight(fixture, monkeypatch):
    _, service, _, _, _, _, calls, client = fixture
    first = create(fixture)
    assert len(calls) == 1
    assert create(fixture) == first and len(calls) == 1
    monkeypatch.setattr(module, "freeze", lambda *_a, **_k: pytest.fail("GET must not inspect runtimes"))
    assert client.get("/api/robodojo-executions/" + first["id"]).status_code == 200
    assert service.list()["items"][0]["id"] == first["id"]
    assert client.get("/api/robodojo-executions/options").json()["models"]["items"][0]["status"] == "NATIVE_VALIDATION_PENDING"


def test_cancellation_invalidates_in_progress_enqueue(fixture, monkeypatch):
    manager, service, raw, *_ = fixture
    value = create(fixture)
    stream = value["streams"][0]["stream_id"]
    entered, release = threading.Event(), threading.Event()
    original = raw._verify
    errors = []

    def slow(value):
        entered.set()
        assert release.wait(5)
        return original(value)

    monkeypatch.setattr(raw, "_verify", slow)

    def enqueue():
        try:
            service.enqueue(value["id"], stream, {})
        except HTTPException as exc:
            errors.append(exc)

    thread = threading.Thread(target=enqueue)
    thread.start()
    try:
        assert entered.wait(5)
        service.cancel(value["id"], stream)
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive() and len(errors) == 1 and errors[0].status_code == 409
    assert manager.queue.empty()


def fake_execution(fixture, monkeypatch, *, cancel=False, fail=False, video=False):
    manager = fixture[0]

    def execute(spec, command, inventory, **kwargs):
        run_id = spec["run_id"]
        assert run_id in manager.execution_leases and kwargs["lease_fds"]
        assert kwargs["ownership"]["run_id"] == run_id
        assert spec["requested_cases"] == 1 and spec["native_step_limit"] == 800
        Path(spec["cwd"]).mkdir(parents=True)
        videos = {}
        if video:
            data = b"synthetic video bytes, not decodable media"
            path = Path(spec["cwd"]) / "case-fixture.mp4"
            path.write_bytes(data)
            videos["cam_head"] = {"path": str(path), "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        if cancel:
            manager.cancel(run_id)
        kwargs["phase"]("finished")
        return {"status": "cancelled" if cancel else "execution_failed" if fail else "completed",
                "run_id": run_id, "requested_cases": 1, "evaluated_cases": 0 if cancel or fail else 1,
                "successes": 0 if cancel or fail else 1, "task_failures": 0,
                "cases": [] if cancel or fail else [{"episode_index": 0, "success": True, "videos": videos}],
                "stop_reason": "fixture failure" if fail else None, "cleanup_complete": True,
                "official_score_available": False}

    monkeypatch.setattr(module, "execute", execute)


def test_manager_dispatches_frozen_native_attempt_and_retains_case_identity(fixture, monkeypatch):
    manager, service, *_ = fixture
    fake_execution(fixture, monkeypatch)
    value = create(fixture)
    stream = value["streams"][0]
    queued = service.enqueue(value["id"], stream["stream_id"], {})
    run_id = queued["streams"][0]["run_id"]
    manager.execute(run_id)
    result = service.attempt(value["id"], stream["stream_id"], run_id)["result"]
    assert result["cases"][0]["case_id"] == stream["case_ids"][0]
    assert service.get(value["id"])["results_complete"]
    assert not result["official_score_available"] and not manager.execution_leases
    manager.delete(run_id)
    assert service.attempt(value["id"], stream["stream_id"], run_id)["run_deleted"]
    assert service.get(value["id"])["streams"][0]["can_resume"]


def test_retry_keeps_cancelled_attempt_and_restarts_whole_configuration(fixture, monkeypatch):
    manager, service, *_ = fixture
    fake_execution(fixture, monkeypatch, cancel=True)
    value = create(fixture)
    stream_id = value["streams"][0]["stream_id"]
    first = service.enqueue(value["id"], stream_id, {})["streams"][0]["run_id"]
    manager.execute(first)
    assert service.get(value["id"])["streams"][0]["can_resume"]
    assert manager.store.get(first)["status"] == "cancelled"
    fake_execution(fixture, monkeypatch)
    second = service.enqueue(value["id"], stream_id, {}, resume=True)["streams"][0]["run_id"]
    assert second != first
    manager.execute(second)
    assert service.attempts(value["id"], stream_id)["total"] == 2
    assert service.get(value["id"])["results_complete"]
    assert service.attempt(value["id"], stream_id, first)["result"]["evaluated_cases"] == 0


def test_changed_runtime_rejects_dispatch_before_engine_start(fixture):
    manager, service, _, _, _, frozen, *_ = fixture
    value = create(fixture)
    run_id = service.enqueue(value["id"], value["streams"][0]["stream_id"], {})["streams"][0]["run_id"]
    frozen["fixture_only"] = "changed"
    with pytest.raises(HTTPException, match="已改变"):
        manager.execute(run_id)
    assert not manager.execution_leases


def test_deletion_requires_idle_and_prevents_future_runs(fixture):
    manager, service, _, _, _, _, _, client = fixture
    value = create(fixture)
    stream_id = value["streams"][0]["stream_id"]
    queued = service.enqueue(value["id"], stream_id, {})
    path = "/api/robodojo-executions/" + value["id"]
    assert client.delete(path).status_code == 409
    service.cancel(value["id"], stream_id)
    assert client.delete(path).status_code == 200
    assert client.post(path + "/streams/" + stream_id + "/resume", json={}).status_code == 409
    manager.delete(queued["streams"][0]["run_id"])
    assert service.attempts(value["id"], stream_id)["items"][0]["run_deleted"]


def test_video_route_binds_case_and_current_bytes(fixture, monkeypatch):
    manager, service, _, _, _, _, _, client = fixture
    fake_execution(fixture, monkeypatch, video=True)
    value = create(fixture)
    stream = value["streams"][0]
    run_id = service.enqueue(value["id"], stream["stream_id"], {})["streams"][0]["run_id"]
    manager.execute(run_id)
    prefix = f'/api/robodojo-executions/{value["id"]}/streams/{stream["stream_id"]}/attempts/{run_id}/cases/'
    url = prefix + stream["case_ids"][0] + '/videos/cam_head'
    response = client.get(url)
    assert response.status_code == 200 and response.content.startswith(b'synthetic video')
    assert client.get(prefix + 'foreign-case/videos/cam_head').status_code == 404
    path = manager.directory / 'runs' / run_id / 'native/case-fixture.mp4'
    path.write_bytes(b'x' * len(response.content))
    assert client.get(url).status_code == 409
    path.unlink()
    assert client.get(url).status_code == 409


def test_other_checkpoint_is_rejected_before_preflight(fixture):
    *_, calls, client = fixture
    response = client.post('/api/robodojo-executions/preview', json={'plan_id': fixture[4]['id'], 'model_id': 'libero-only'})
    assert response.status_code == 422 and not calls


def test_full_protocol_binds_6300_cases_to_three_matching_checkpoints():
    plan = expand_plan(PROTOCOL_ID)
    contract = execution_contract(plan)
    assert len(contract['streams']) == 54 * 3
    assert sum(stream['requested_cases'] for stream in contract['streams']) == 6300
    assert sorted(case_id for stream in contract['streams'] for case_id in stream['case_ids']) == sorted(
        case['case_id'] for case in plan['cases'])
    for stream in contract['streams']:
        assert stream['model_id'] == f"robodojo-pi05-seed{stream['eval_seed']}"
        assert stream['budget_kind'] == 'native'


def test_explicit_checkpoint_mismatch_fails_before_asset_preflight(fixture):
    _, service, _, _, plan, _, calls, _ = fixture
    with pytest.raises(HTTPException, match='checkpoint must match'):
        service.create({'plan_id': plan['id'], 'model_id': 'robodojo-pi05-seed1'})
    assert not calls


def test_three_seed_invocations_launch_matching_policy_and_layout(fixture, monkeypatch):
    manager, service, _, plans, _, _, calls, _ = fixture
    protocol = get_protocol(PROTOCOL_ID)
    plan = plans.create({'name': 'Three seed fixture', 'selection': {'protocol_id': PROTOCOL_ID,
        'expected_sha256': protocol['sha256'], 'configuration_ids': ['stack_bowls'], 'overrides': {'episodes': 1}}})
    value = service.create({'plan_id': plan['id']})
    assert value['model_ids'] == [f'robodojo-pi05-seed{seed}' for seed in range(3)]
    assert calls == [{'configurations': ['stack_bowls'], 'seeds': [0, 1, 2], 'asset_component': 'assets', 'verify_bytes': False}]
    seen = []

    def execute(spec, command, inventory, **kwargs):
        seed = spec['eval_seed']
        Path(spec['cwd']).mkdir(parents=True)
        assert command[command.index('--seed') + 1] == str(seed)
        assert command[command.index('--checkpoint') + 1].endswith(f'checkpoint-{seed}')
        assert inventory == {'fixture_seed': seed}
        seen.append(seed)
        return {'status': 'completed', 'cases': [{'episode_index': 0, 'success': False, 'videos': {}}],
                'requested_cases': 1, 'evaluated_cases': 1, 'successes': 0, 'task_failures': 1,
                'cleanup_complete': True, 'official_score_available': False}

    monkeypatch.setattr(module, 'execute', execute)
    for stream in value['streams']:
        queued = service.enqueue(value['id'], stream['stream_id'], {})
        run_id = next(row['run_id'] for row in queued['streams'] if row['stream_id'] == stream['stream_id'])
        assert manager.store.get(run_id)['model_id'] == stream['model_id']
        manager.execute(run_id)
    assert seen == [0, 1, 2]
    assert service.get(value['id'])['results_complete']

def test_default_separates_training_and_evaluation_seed(fixture, monkeypatch):
    manager, service, _, plans, *_ = fixture
    plan = plans.create({'name': 'Fixed weights', 'selection': {'protocol_id': DEFAULT_PROTOCOL,
        'expected_sha256': get_protocol(DEFAULT_PROTOCOL)['sha256'],
        'configuration_ids': ['stack_bowls'], 'overrides': {'episodes': 1}}})
    with pytest.raises(HTTPException, match='Select one compatible checkpoint'):
        service.create({'plan_id': plan['id']})
    value = service.create({'plan_id': plan['id'], 'model_id': 'robodojo-pi05-seed2'})
    assert value['model_ids'] == ['robodojo-pi05-seed2']
    seeds = []

    def execute(spec, command, inventory, **kwargs):
        seed = spec['eval_seed']
        Path(spec['cwd']).mkdir(parents=True)
        assert command[command.index('--seed') + 1] == '2'
        assert command[command.index('--checkpoint') + 1].endswith('checkpoint-2')
        assert command[command.index('--policy-seed') + 1] == str(seed)
        assert inventory == {'fixture_seed': seed} and spec['serial']
        seeds.append(seed)
        return {'status': 'completed', 'cases': [{'episode_index': 0, 'success': True, 'videos': {}}],
                'requested_cases': 1, 'evaluated_cases': 1, 'successes': 1, 'task_failures': 0,
                'native_result': {'score': 100}, 'cleanup_complete': True, 'official_score_available': False}

    monkeypatch.setattr(module, 'execute', execute)
    for stream in service.enqueue_pending(value['id'], {})['streams']:
        assert manager.store.get(stream['run_id'])['model_id'] == value['model_id']
        manager.execute(stream['run_id'])
    assert seeds == [0, 1, 2]
    detail = service.get(value['id'])
    assert detail['results_complete'] and detail['scores'] is None


def test_default_scores_weight_dimensions_and_report_seed_variation():
    import statistics
    streams = execution_contract(expand_plan(DEFAULT_PROTOCOL))['streams']
    assert len(streams) == 162 and sum(s['requested_cases'] for s in streams) == 6300
    assert len({s['task_id'] for s in streams}) == 42
    assert {s['dimension'] for s in streams} == {'generalization', 'precision', 'memory', 'long-horizon', 'open'}
    for row in streams:
        assert row['eval_seed'] == row['policy_seed'] and 'model_id' not in row
        # Only one variant of the generalization tasks succeeds at seed 0.
        ok = row['dimension'] == 'generalization' and row['configuration_id'] == row['task_id'] and row['eval_seed'] == 0
        row.update(evaluated_cases=row['requested_cases'], successes=row['requested_cases'] * ok,
                   progress_score=100 if ok else 25)
    detail = {'classification': 'complete', 'results_complete': True, 'streams': streams}
    scores = module.default_scores(detail)
    assert scores['seeds'][0]['dimensions']['generalization']['success_rate'] == .5
    assert scores['success_rate'] == pytest.approx({'mean': 0.1/3, 'std': statistics.pstdev([.1, 0., 0.])})
    assert scores['progress_score']['mean'] == pytest.approx(27.5)
    assert module.default_scores({**detail, 'results_complete': False}) is None


def test_comparison_uses_the_default_five_dimension_score():
    from local_platform.evaluation.comparison.native import _summary
    plan = expand_plan(DEFAULT_PROTOCOL)
    streams = execution_contract(plan)['streams']
    value = {'id': 'fixture', 'plan_id': 'plan', 'created_at': '', 'name': '', 'plan': plan,
             'model_id': 'fixture-model', 'protocol_id': DEFAULT_PROTOCOL}
    records = {}
    for i, stream in enumerate(streams):
        success = stream['dimension'] == 'memory'
        records[i] = {'stream': stream, 'latest': {'status': 'succeeded', 'run_deleted': False, 'run_id': str(i)},
                      'result': {'status': 'completed', 'cleanup_complete': True,
                                 'native_result': {'score': 100 if success else 0}},
                      'cases': {case: {'success': success} for case in stream['case_ids']}}
    summary = _summary(value, records, 'robodojo_native', ())
    assert summary['progress']['successes'] == 900
    assert summary['progress']['success_rate'] == pytest.approx(1/5)
    assert summary['scores']['progress_score']['mean'] == 20
    assert _summary(value, records, 'robodojo_native', ('0',))['scores'] is None
    # An older unreclaimed remote attempt keeps a stream busy even after its retry succeeded.
    remote = _summary(value, records, 'robodojo_native', (), {1})
    assert remote['status'] == 'running' and not remote['results_complete'] and remote['scores'] is None

def test_local_preview_is_bound_to_selection_and_reused_through_enqueue(fixture):
    manager, service, raw, _, plan, _, calls, client = fixture
    base = "/api/robodojo-executions"
    request = {"plan_id": plan["id"], "asset_component": "assets-stack-bowls-seed0"}
    preview = client.post(base + "/preview", json=request).json()
    params = {"check_id": preview["preparation_id"]}
    assert client.post(base, params=params, json={**request, "name": "different"}).status_code == 409
    created = client.post(base, params=params, json=request).json()
    service.enqueue_pending(created["id"], {})
    assert [check["verify_bytes"] for check in calls] == [False]
    raw.prepare_run(manager.queue.get_nowait())
    assert [check["verify_bytes"] for check in calls] == [False, True]
    raw._local_previews.clear()
    assert client.post(base, params=params, json=request).status_code == 201
    assert not calls[-1]["verify_bytes"]
