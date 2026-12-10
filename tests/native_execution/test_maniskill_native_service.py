"""Synthetic API/queue evidence verifies control flow, never native admission."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.maniskill_execution import service as module
from local_platform.maniskill_execution.api import mount_maniskill_execution_api
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.runs.manager import Manager

PROTOCOL = "maniskill-ppo-readme-example.v1"
BINDING = "maniskill-ppo.PushCube-v1.pd_joint_delta_pos"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    manager = Manager(tmp_path / ".local-data")
    plans = ProtocolPlanService(manager.directory)
    protocol = get_protocol(PROTOCOL)
    plan = plans.create({"name": "Synthetic PPO service", "selection": {"protocol_id": PROTOCOL,
        "expected_sha256": protocol["sha256"], "overrides": {"episodes": 2}}})
    catalog = tmp_path / module.CATALOG
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes((ROOT / module.CATALOG).read_bytes())
    frozen = {"fixture": True, "sha256": digest({"fixture": True})}
    calls = []
    def freeze(*args, **kwargs):
        calls.append(kwargs)
        return deepcopy(frozen)
    monkeypatch.setattr(module, "freeze", freeze)
    raw = module.ManiSkillExecutionService(manager, plans, project=tmp_path)
    lifecycle, plans, wrapped = bind_evaluation_lifecycle(manager, plans, maniskill_execution=raw)
    service = wrapped['maniskill_execution']
    manager.register_run_handler("maniskill_native", service)
    app = FastAPI()
    mount_maniskill_execution_api(app, service)
    mount_evaluation_lifecycle_api(app, lifecycle)
    manager.compute_lock.start()
    yield manager, service, raw, plans, plan, frozen, calls, TestClient(app)
    manager.compute_lock.close()
    manager.store.db.close()


def create(fixture):
    return fixture[1].create({"plan_id": fixture[4]["id"]}, "fixture-create")


def fake_execution(fixture, monkeypatch, *, cancel=False, failure=False):
    manager = fixture[0]
    def execute(spec, **kwargs):
        run_id = kwargs["ownership"]["run_id"]
        assert run_id in manager.execution_leases and kwargs["lease_fds"]
        assert spec["binding"]["id"] == BINDING and spec["num_eval_steps"] == 100
        assert spec["requested_cases"] == 2 and kwargs["log_bytes"] <= 8 * 1024**2
        output = Path(spec["cwd"])
        output.mkdir(parents=True)
        cases = []
        if cancel:
            manager.cancel(run_id)
        if not cancel and not failure:
            for index in range(2):
                data = f"synthetic-video-{index}".encode()
                path = output / f"{index}.mp4"
                path.write_bytes(data)
                cases.append({"episode_index": index, "success_once": True, "success_at_end": False,
                    "native_episode_seed": 123 + index,
                    "video": {"path": str(path), "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}})
        kwargs["phase"]("finished")
        return {"status": "cancelled" if cancel else "failed" if failure else "completed",
                "cases": cases, "completed_cases": len(cases), "requested_cases": 2,
                "execution_errors": int(failure), "metrics": {} if not cases else {"success_once": 1., "success_at_end": 0.},
                "stop_reason": "synthetic failure" if failure else None, "cleanup_complete": True,
                "official_score_comparable": False, "video_decode_verified": False}
    monkeypatch.setattr(module, "execute", execute)


def run_attempt(fixture):
    manager, service, *_ = fixture
    value = create(fixture)
    stream = value["streams"][0]
    run_id = service.enqueue(value["id"], stream["stream_id"], {})["streams"][0]["run_id"]
    manager.execute(run_id)
    return value, stream, run_id


def test_http_freezes_exact_checkpoint_without_accepting_arbitrary_models(fixture, monkeypatch):
    manager, service, _, _, plan, _, calls, client = fixture
    response = client.post('/api/maniskill-executions', json={"plan_id": plan["id"]},
                           headers={"Idempotency-Key": "fixture-create"})
    assert response.status_code == 201
    value = response.json()
    assert value["model_ids"] == [BINDING] and "model_id" not in value
    assert create(fixture) == value and len(calls) == 1
    assert calls[0] == {"protocol_id": PROTOCOL, "configurations": [BINDING]}
    monkeypatch.setattr(module, "freeze", lambda *a, **kw: pytest.fail("GET must not repeat preflight"))
    assert client.get('/api/maniskill-executions/' + value['id']).status_code == 200
    options = client.get('/api/maniskill-executions/options').json()
    assert len(options["models"]["items"]) == 26
    assert all(row["status"] == "NATIVE_VALIDATION_PENDING" for row in options["models"]["items"])
    assert client.post('/api/maniskill-executions/preview', json={"plan_id": plan["id"], "model_id": "libero-only"}).status_code == 422


def test_native_metrics_seeds_and_case_video_are_preserved(fixture, monkeypatch):
    manager, service, *_, client = fixture
    fake_execution(fixture, monkeypatch)
    value, stream, run_id = run_attempt(fixture)
    current = service.get(value['id'])
    assert current['results_complete'] and not manager.execution_leases
    assert current['streams'][0]['metrics'] == {"success_once": 1., "success_at_end": 0.}
    assert 'successes' not in current['streams'][0]
    result = service.attempt(value['id'], stream['stream_id'], run_id)['result']
    assert [c['case_id'] for c in result['cases']] == stream['case_ids']
    assert [c['native_episode_seed'] for c in result['cases']] == [123, 124]
    assert not result['official_score_comparable']
    run = manager.store.get(run_id)
    assert (run['benchmark_id'], run['task_id'], run['model_id']) == ('maniskill', 'PushCube-v1', BINDING)
    prefix = f"/api/maniskill-executions/{value['id']}/streams/{stream['stream_id']}/attempts/{run_id}/cases/"
    video_url = prefix + stream['case_ids'][1] + '/videos/native_render'
    assert client.get(video_url).content == b'synthetic-video-1'
    assert client.get(prefix + stream['case_ids'][1] + '/videos/fake_camera').status_code == 404
    path = Path(result['cases'][1]['video']['path'])
    from unittest.mock import patch
    original = Path.open
    def no_video_hash(target, *args, **kwargs):
        if target == path:
            raise AssertionError('warm video lookup must not rehash media')
        return original(target, *args, **kwargs)
    with patch.object(Path, 'open', no_video_hash):
        assert service.video(value['id'], stream['stream_id'], run_id, stream['case_ids'][1], 'native_render') == path
    before = path.stat()
    path.write_bytes(b'x' * before.st_size)
    import os
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert client.get(video_url).status_code == 409
    with pytest.raises(HTTPException, match='结果和录像'):
        manager.delete(run_id)


@pytest.mark.parametrize('mode', ['cancel', 'failure'])
def test_retry_retains_operational_failure_without_inventing_task_failures(fixture, monkeypatch, mode):
    manager, service, *_ = fixture
    fake_execution(fixture, monkeypatch, cancel=mode == 'cancel', failure=mode == 'failure')
    value, stream, first = run_attempt(fixture)
    result = service.attempt(value['id'], stream['stream_id'], first)['result']
    assert not service.get(value['id'])['results_complete']
    assert result['completed_cases'] == 0 and result['metrics'] == {} and 'task_failures' not in result
    assert result['execution_errors'] == int(mode == 'failure')
    fake_execution(fixture, monkeypatch)
    second = service.enqueue(value['id'], stream['stream_id'], {}, resume=True)['streams'][0]['run_id']
    manager.execute(second)
    assert second != first and service.get(value['id'])['results_complete']
    assert service.attempts(value['id'], stream['stream_id'])['total'] == 2


def test_changed_assets_block_dispatch_before_engine_start(fixture, monkeypatch):
    manager, service, _, _, _, frozen, *_ = fixture
    value = create(fixture)
    run_id = service.enqueue(value['id'], value['streams'][0]['stream_id'], {})['streams'][0]['run_id']
    frozen['fixture'] = 'changed bytes'
    monkeypatch.setattr(module, 'execute', lambda *a, **kw: pytest.fail('Changed inputs must not execute'))
    with pytest.raises(HTTPException, match='已改变'):
        manager.execute(run_id)
    assert not manager.execution_leases


def test_deleted_execution_cannot_resume_and_child_is_protected_until_parent_deleted(fixture):
    manager, service, *_, client = fixture
    value = create(fixture)
    stream = value['streams'][0]['stream_id']
    run_id = service.enqueue(value['id'], stream, {})['streams'][0]['run_id']
    url = '/api/maniskill-executions/' + value['id']
    assert client.delete(url).status_code == 409
    service.cancel(value['id'], stream)
    with pytest.raises(HTTPException, match='结果和录像'):
        manager.delete(run_id)
    assert client.delete(url).status_code == 200
    assert client.post(url + '/streams/' + stream + '/resume', json={}).status_code == 409
    manager.delete(run_id)
    assert service.attempts(value['id'], stream)['items'][0]['run_deleted']


def test_log_budget_cannot_exceed_native_collector_limit(fixture):
    *_, client = fixture
    value = create(fixture)
    path = f"/api/maniskill-executions/{value['id']}/streams/{value['streams'][0]['stream_id']}/execute"
    assert client.post(path, json={'log_bytes': 8 * 1024**2 + 1}).status_code == 422


def test_recovered_success_flag_without_sealed_evidence_is_not_complete(fixture, monkeypatch):
    manager, service, *_ = fixture
    value = create(fixture)
    stream = value['streams'][0]['stream_id']
    run_id = service.enqueue(value['id'], stream, {})['streams'][0]['run_id']
    manager.store.update(run_id, status='succeeded')
    current = service.get(value['id'])
    assert not current['results_complete']
    fake_execution(fixture, monkeypatch)
    retry = service.enqueue(value['id'], stream, {}, resume=True)['streams'][0]['run_id']
    assert retry != run_id
    manager.execute(retry)
    assert service.get(value['id'])['results_complete']


def test_mutated_evidence_is_rejected_by_detail_and_attempt(fixture, monkeypatch):
    manager, service, *_ = fixture
    fake_execution(fixture, monkeypatch)
    value, stream, run_id = run_attempt(fixture)
    with manager.store.lock, manager.store.db:
        row = manager.store.db.execute('SELECT result FROM maniskill_attempt_state WHERE run_id=?', (run_id,)).fetchone()
        result = json.loads(row[0])
        result['cases'][0]['native_episode_seed'] += 1
        manager.store.db.execute('UPDATE maniskill_attempt_state SET result=? WHERE run_id=?', (json.dumps(result), run_id))
    with pytest.raises(HTTPException, match='摘要'):
        service.get(value['id'])
    with pytest.raises(HTTPException, match='摘要'):
        service.attempt(value['id'], stream['stream_id'], run_id)


def multi_seed_execution(fixture):
    protocol = get_protocol(PROTOCOL)
    plan = fixture[3].create({"name": "Synthetic three-seed queue", "selection": {
        "protocol_id": PROTOCOL, "expected_sha256": protocol["sha256"],
        "overrides": {"episodes": 2, "eval_seeds": [1, 2, 3]}}})
    return fixture[1].create({"plan_id": plan["id"]})


def test_execute_pending_queues_once_without_retrying_failed_attempts(fixture):
    manager, service, raw, _, _, _, calls, client = fixture
    value = multi_seed_execution(fixture)
    first = service.enqueue(value["id"], value["streams"][0]["stream_id"], {"wall_seconds": 100})
    old = first["streams"][0]["run_id"]
    manager.store.update(old, status="failed", error="synthetic previous failure")
    before = len(calls)
    response = client.post(f"/api/maniskill-executions/{value['id']}/execute-pending", json={"wall_seconds": 200})
    assert response.status_code == 200
    assert len(calls) == before, "Enqueuing a batch must not repeat the native input probe"
    result = response.json()
    assert result["streams"][0]["run_id"] == old
    assert [row["status"] for row in result["streams"]] == ["failed", "queued", "queued"]
    summary = client.get("/api/maniskill-executions").json()["items"][0]
    assert "streams" not in summary and summary["active_streams"] == 2
    ids = [row["run_id"] for row in result["streams"]]
    again = service.enqueue_pending(value["id"], {"wall_seconds": 300})
    assert [row["run_id"] for row in again["streams"]] == ids
    assert manager.queue.qsize() == 3
    assert manager.store.get(ids[1], private=True)["_maniskill_budget"]["wall_seconds"] == 200
    response = client.post(f"/api/maniskill-executions/{value['id']}/cancel")
    assert response.status_code == 200
    assert [row["status"] for row in response.json()["streams"]] == ["failed", "cancelled", "cancelled"]
    assert response.json()["active_streams"] == 0


def test_pending_batch_rolls_back_before_queue_publication(fixture):
    import sqlite3
    manager, service, *_ = fixture
    value = multi_seed_execution(fixture)
    with manager.store.db:
        manager.store.db.execute("""CREATE TRIGGER fail_third_fixture BEFORE INSERT ON runs
            WHEN json_extract(NEW.payload,'$.seed')=3
            BEGIN SELECT RAISE(ABORT,'synthetic queue failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic queue failure"):
        service.enqueue_pending(value["id"], {"wall_seconds": 100})
    assert manager.queue.empty()
    for table in ("runs", "maniskill_stream_runs", "maniskill_attempt_state"):
        assert manager.store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("failed_seed", [1, 2], ids=["first-log", "middle-log"])
@pytest.mark.parametrize("failure_mode", ["ABORT", "ROLLBACK"])
def test_pending_log_failure_rolls_back_and_allows_retry(fixture, failed_seed, failure_mode):
    import sqlite3
    manager, service, *_, client = fixture
    value = multi_seed_execution(fixture)
    with manager.store.db:
        manager.store.db.execute(f"""CREATE TRIGGER fail_queue_log BEFORE INSERT ON logs
            WHEN (SELECT json_extract(payload,'$.seed') FROM runs WHERE id=NEW.run_id)={failed_seed}
            BEGIN SELECT RAISE({failure_mode},'synthetic queue log failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic queue log failure"):
        service.enqueue_pending(value["id"], {"wall_seconds": 100})
    assert manager.queue.empty()
    for table in ("runs", "maniskill_stream_runs", "maniskill_attempt_state", "logs"):
        assert manager.store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    current = service.get(value["id"])
    assert current["active_streams"] == 0
    assert all(row["status"] == "ready" and row["can_execute"] and row["run_id"] is None
               for row in current["streams"])

    with manager.store.db:
        manager.store.db.execute("DROP TRIGGER fail_queue_log")
    response = client.post(f"/api/maniskill-executions/{value['id']}/execute-pending",
                          json={"wall_seconds": 100})
    assert response.status_code == 200, response.text
    queued = response.json()
    run_ids = [row["run_id"] for row in queued["streams"]]
    assert len(set(run_ids)) == 3 and queued["active_streams"] == 3
    assert all(row["status"] == "queued" for row in queued["streams"])
    assert [row["run_id"] for row in service.enqueue_pending(value["id"], {})["streams"]] == run_ids
    assert [manager.queue.get_nowait() for _ in run_ids] == run_ids
    assert manager.queue.empty()
    for run_id in run_ids:
        logs = manager.store.logs(run_id)["lines"]
        assert len(logs) == 1 and logs[0]["level"] == "info" and "原生配置入队" in logs[0]["message"]


def test_stop_all_cancels_slow_batch_preflight_without_late_dispatch(fixture, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    manager, service, raw, *_ = fixture
    value = multi_seed_execution(fixture)
    entered, release = Event(), Event()
    original = raw._verify
    def slow(current):
        entered.set()
        assert release.wait(5)
        return original(current)
    monkeypatch.setattr(raw, "_verify", slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(service.enqueue_pending, value["id"], {"wall_seconds": 100})
        assert entered.wait(5)
        try:
            service.cancel(value["id"])
        finally:
            release.set()
        with pytest.raises(HTTPException, match="预检期间已取消"):
            pending.result(timeout=5)
    assert manager.queue.empty()


def test_concurrent_pending_batches_do_not_duplicate_streams(fixture):
    from concurrent.futures import ThreadPoolExecutor
    manager, service, *_ = fixture
    value = multi_seed_execution(fixture)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(service.enqueue_pending, value["id"], {"wall_seconds": 100}) for _ in range(2)]
        results = [future.result(timeout=5) for future in pending]
    assert manager.queue.qsize() == 3
    assert [row["run_id"] for row in results[0]["streams"]] == [row["run_id"] for row in results[1]["streams"]]


def test_visual_model_coverage_and_one_queue_item_per_supported_task(fixture, monkeypatch):
    manager, service, _, plans, *_, client = fixture
    protocol = get_protocol(module.VISUAL_PROTOCOL)
    plan = plans.create({"name": "Seven visual tasks", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"]}})
    payload = {"plan_id": plan["id"], "model_id": "two-task-model"}
    response = client.post('/api/maniskill-executions/preview', json=payload)
    assert response.status_code == 409 and "visual policy" in response.json()["detail"]
    def freeze(project, streams, model_id):
        assert model_id == payload["model_id"]
        value = {"schema": "maniskill-visual-preflight.v1", "model_id": model_id,
                 "model": {"tasks": ["PickCube-v1", "PushCube-v1"]}}
        return {**value, "sha256": digest(value)}
    monkeypatch.setattr(module.visual, "freeze", freeze)
    detail = service.create(payload)
    assert detail["requested_cases"] == 700 and not detail["default_score_complete"]
    unknown = next(s for s in detail["streams"] if s["status"] == "unsupported")
    assert not unknown["can_execute"]
    with pytest.raises(HTTPException, match="不在模型支持范围"):
        service.enqueue(detail["id"], unknown["stream_id"], {})
    detail = service.enqueue_pending(detail["id"], {})
    assert [s["task_id"] for s in detail["streams"] if s["status"] == "queued"] == ["PushCube-v1", "PickCube-v1"]
    assert sum(s["status"] == "unsupported" for s in detail["streams"]) == 5
    assert service.list()["items"] == [{k: v for k, v in detail.items() if k != "streams"}]
    assert not detail["metrics"]
    assert all(manager.store.get(s["run_id"])["episodes"] == 100 for s in detail["streams"] if s["run_id"])
    service.cancel(detail["id"])


def test_visual_cancel_preserves_only_sealed_full_horizon_evidence(tmp_path):
    stream = {"max_steps": 50, "requested_cases": 100}
    spec = {"cwd": str(tmp_path), "catalog_sha256": "test", "visual": {"stream": stream}}
    row = {"episode_index": 0, "native_episode_seed": 0, "success_once": True,
           "success_at_end": False, "steps": 50, "return": 4.5}
    (tmp_path / "episode-0.json").write_text(json.dumps(row))
    (tmp_path / "0.mp4").write_bytes(b"test video")
    (tmp_path / "1.mp4").write_bytes(b"unfinished video")
    result = module.visual.collect(spec, exit_code=-15, cancelled=True)
    assert result["completed_cases"] == 1 and result["requested_cases"] == 100 and result["metrics"] == {}
    assert result["cases"][0]["success_once"] and not result["cases"][0]["success_at_end"]
    spec["visual"]["stream"]["requested_cases"] = 1
    assert module.visual.collect(spec, exit_code=0)["metrics"] == {
        "success_once": 1, "success_at_end": 0, "return": 4.5}


@pytest.mark.parametrize("classification,complete,score", [
    ("complete", True, True), ("custom", True, False), ("official_subset", True, False),
    ("complete", False, False)])
def test_visual_default_score_requires_complete_standard_coverage(fixture, monkeypatch, classification, complete, score):
    from local_platform.native.execution_service import NativeExecutionService
    service = fixture[2]
    supported = [f"task-{n}" for n in range(7)]
    monkeypatch.setattr(service, "_load", lambda identifier: {"preflight": {"model": {"tasks": supported}}})
    rows = [{"task_id": task, "metrics": {"success_once": i / 6, "success_at_end": 0, "return": i}}
            for i, task in enumerate(supported)]
    monkeypatch.setattr(NativeExecutionService, "_detail", lambda self, identifier: {"protocol_id": module.VISUAL_PROTOCOL,
        "classification": classification, "results_complete": complete, "streams": rows})
    result = service.get("test")
    assert result["default_score_complete"] is score
    assert result["metrics"] == ({"success_once": .5, "success_at_end": 0, "return": 3} if score else {})


def test_visual_input_contains_native_sensors_and_only_permitted_robot_and_goal_fields():
    from local_platform.maniskill_execution.visual_worker import policy_observation
    obs = {"sensor_data": {"base_camera": {"rgb": 123, "depth": 456}},
           "agent": {"qpos": [1], "qvel": [2], "controller": "private"},
           "extra": {"tcp_pose": [3], "goal_pos": [4], "obj_pose": [5], "reached_goal": True}}
    assert policy_observation(obs) == {"rgb/base_camera": 123, "agent/qpos": [1], "agent/qvel": [2],
                                       "extra/tcp_pose": [3], "extra/goal_pos": [4]}
