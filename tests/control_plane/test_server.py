from local_platform.runs import repository as run_repository
from local_platform.runs import bindings as run_bindings
import json
import importlib.metadata
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from local_platform import runtimes
from local_platform.installation_paths import installation_path
from local_platform.runs.manager import Manager
from local_platform.runs.repository import Store
from local_platform.app.factory import create_app
from tests.control_plane.authenticated import authenticated_client


SPEC = dict(benchmark_id="libero", task_id="synthetic-control-plane-task", backend_id="cpu", policy_id="random", episodes=2, max_steps=30, seed=42)


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Control-plane contract fixture; actual native dependencies are tested separately.
    monkeypatch.setattr(run_bindings, "result_packages", lambda spec: ("gymnasium",))
    monkeypatch.setattr(runtimes, "get_catalog", lambda config: [{"id": "libero", "tasks": [{"id": "synthetic-control-plane-task"}], "backends": [{"id": "cpu", "runtime_id": "local", "available": True, "python": sys.executable, "python_version": sys.version.split()[0], "versions": {"gymnasium": importlib.metadata.version("gymnasium")}}], "policies": [{"id": "random"}]}])
    monkeypatch.setattr(runtimes, "probe_system", lambda config: {"cpu_count": 1})
    worker = tmp_path / "worker.py"
    worker.write_text('''import argparse,importlib.metadata,json,sys,time
from pathlib import Path
p=argparse.ArgumentParser(); p.add_argument('--spec'); p.add_argument('--output-dir'); args=p.parse_args()
out=Path(args.output_dir); spec=json.loads(Path(args.spec).read_text())
if spec['seed']==100: time.sleep(30)
if spec['seed']==101: raise RuntimeError('native engine failed')
if spec['seed']==102: sys.exit(0)
episodes=[]
for i in range(spec['episodes']):
 item={'episode':i+1,'seed':spec['seed']+i,'reward':1.0,'steps':3,'success':None,'terminated':False,'truncated':True}
 episodes.append(item)
 print(json.dumps(dict(item,type='episode')),flush=True)
provenance={name:spec[name+'_id'] for name in ('benchmark','task','backend','policy')}
provenance.update(seed=spec['seed'],versions={'gymnasium':importlib.metadata.version('gymnasium')},python=sys.version.split()[0],executable=sys.executable,is_mock=False,eligible_for_comparison=False)
if spec['seed']==103: provenance={}
if spec['seed']==104: provenance['task']='Pendulum-v1'
if spec['seed']==105: provenance['versions']['gymnasium']='0.changed'
if spec['seed']==106: provenance['executable']='/another/runtime/python'
if spec['seed']==107: provenance['is_mock']=True
if spec['seed']==108: episodes[1]['episode']=1
result={'episodes':episodes,'summary':{'episodes':len(episodes)},'trajectory':[],'provenance':provenance,'validation_kind':'environment_smoke_test'}
(out/'result.json').write_text(json.dumps(result))
''')
    monkeypatch.setattr(run_repository, "WORKER_SCRIPT", worker)
    monkeypatch.setattr(runtimes, "build_command", lambda *args: pytest.fail("execution must not reselect a runtime"))
    app = create_app(tmp_path / "data")
    with authenticated_client(app) as test_client:
        yield test_client


def wait(client, run_id, terminal=True):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] in ({"succeeded", "failed", "cancelled"} if terminal else {"running"}):
            return run
        time.sleep(.025)
    raise AssertionError(run)


def test_subprocess_result_persistence_and_idempotency(client):
    first = client.post("/api/runs", json=SPEC, headers={"Idempotency-Key": "same"})
    assert first.status_code == 202
    run_id = first.json()["id"]
    repeat = client.post("/api/runs", json=SPEC, headers={"Idempotency-Key": "same"})
    assert repeat.json()["id"] == run_id
    conflict = client.post("/api/runs", json=dict(SPEC, seed=43), headers={"Idempotency-Key": "same"})
    assert conflict.status_code == 409
    done = wait(client, run_id)
    assert done["status"] == "succeeded"
    assert done["completed_episodes"] == 2
    assert len(done["result"]["episodes"]) == 2
    assert "_runtime_config" not in done
    assert "_command_prefix" not in done
    assert done["execution_binding"]["python"] == sys.executable
    assert done["execution_binding"]["runtime_id"] == "local"
    assert client.get(f"/api/runs/{run_id}/artifacts/result.json").status_code == 200
    logs = client.get(f"/api/runs/{run_id}/logs").json()
    assert len(logs["lines"]) >= 4
    assert client.get(f"/api/runs/{run_id}/logs?cursor={logs['cursor']}").json()["lines"] == []
    directory = client.app.state.manager.directory
    reopened = Store(directory)
    assert reopened.get(run_id)["result"] == done["result"]


def test_cancellation_barrier_and_queue(client):
    running_id = client.post("/api/runs", json=dict(SPEC, seed=100)).json()["id"]
    wait(client, running_id, terminal=False)
    queued_id = client.post("/api/runs", json=SPEC).json()["id"]
    assert client.get(f"/api/runs/{queued_id}").json()["status"] == "queued"
    assert client.post(f"/api/runs/{queued_id}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/api/runs/{running_id}/cancel").json()["status"] == "cancelled"
    assert wait(client, running_id)["result"] is None
    assert wait(client, queued_id)["result"] is None


@pytest.mark.parametrize("seed", [101, 102])
def test_worker_failure_or_missing_artifact_cannot_succeed(client, seed):
    run_id = client.post("/api/runs", json=dict(SPEC, seed=seed)).json()["id"]
    result = wait(client, run_id)
    assert result["status"] == "failed"
    assert result["result"] is None
    assert result["error"]


def test_unknown_backend_unavailable_runtime_and_limits(client, monkeypatch):
    assert client.post("/api/runs", json=dict(SPEC, backend_id="physx")).status_code == 422
    assert client.post("/api/runs", json=dict(SPEC, task_id="shell-command")).status_code == 422
    assert client.post("/api/runs", json=dict(SPEC, episodes=500)).status_code == 422
    assert client.post("/api/runs", json=dict(SPEC, image="untrusted")).status_code == 422
    manager = client.app.state.manager
    catalog, _ = manager.inspect()
    catalog[0]["backends"][0]["available"] = False
    catalog[0]["backends"][0]["reason"] = "runtime unavailable"
    assert client.post("/api/runs", json=SPEC).status_code == 409
    assert client.get("/api/runs").json()["items"] == []


def test_same_origin_settings_validation_and_unknown_routes(client):
    assert client.post("/api/runs", json=SPEC, headers={"Origin": "https://foreign.example"}).status_code == 403
    assert client.get("/api/health", headers={"Host": "foreign.example"}).status_code == 400
    assert client.put("/api/settings", json={"runtimes": {"local": {"python": "/bin/sh"}}}).status_code == 422
    assert client.get("/api/no-such-endpoint").status_code == 404
    assert client.get("/api/runs/no-such-run").status_code == 404


def test_generation_runtime_settings_survive_benchmark_only_clients(client):
    configured = {name: {"python": sys.executable} for name in
                  ("generation-maniskill", "generation-mujoco", "generation-isaacsim")}
    response = client.put("/api/settings", json={"runtimes": configured})
    assert response.status_code == 200
    saved = response.json()["runtimes"]
    response = client.put("/api/settings", json={"runtimes": {"maniskill": {"python": sys.executable}}})
    assert response.status_code == 200
    assert all(response.json()["runtimes"][name] == value for name, value in saved.items())
    response = client.put("/api/settings", json={"runtimes": {"generation-mujoco": {}}})
    assert response.json()["runtimes"]["generation-mujoco"]["python"] == ""
    assert client.put("/api/settings", json={"runtimes": {"generation-arbitrary": {"python": sys.executable}}}).status_code == 422


def test_concurrent_settings_saves_keep_a_valid_file(client):
    from concurrent.futures import ThreadPoolExecutor
    names = ("generation-maniskill", "generation-mujoco", "generation-isaacsim", "maniskill") * 5
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda name: client.put("/api/settings", json={"runtimes": {name: {"python": sys.executable}}}).status_code, names))
    assert codes == [200] * len(names)
    directory = client.app.state.manager.directory
    json.loads((directory / "settings.json").read_text())
    assert not list(directory.glob("settings*.tmp"))


def test_runtime_patch_only_updates_explicit_fields(client, tmp_path):
    path = client.app.state.manager.directory / "settings.json"
    previous = {"runtimes": {"maniskill": {"source_path": "/old/missing/source"},
                             "libero": {"source_path": str(tmp_path)}}, "resource_policy": {"cpu": 3}}
    path.write_text(json.dumps(previous))
    change = {"runtimes": {"libero": {"python": sys.executable}}}
    saved = client.patch("/api/settings", json=change)
    assert saved.status_code == 200
    expected = json.loads(json.dumps(previous))
    expected["runtimes"]["libero"]["python"] = installation_path(sys.executable, portable=True)
    assert saved.json() == expected
    assert client.patch("/api/settings", json={"runtimes": {"libero": {"source_path": "/absent/source"}}}).status_code == 422
    assert client.get("/api/settings").json() == expected
    assert client.patch("/api/settings", json={"runtimes": {"libero": {"python": ""}}}).json() == previous
    cleared = client.patch("/api/settings", json={"runtimes": {"libero": {"source_path": ""}}})
    assert cleared.json()["runtimes"] == {"maniskill": previous["runtimes"]["maniskill"]}


def test_saved_paths_follow_the_project_after_a_move(client, tmp_path, monkeypatch):
    from local_platform.app import api as platform_api
    from local_platform.runs import manager as runs_manager

    first = tmp_path / "first checkout"
    second = tmp_path / "moved checkout"
    (first / "env/bin").mkdir(parents=True)
    (first / "env/bin/python").symlink_to(sys.executable)
    (first / "sources").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(platform_api, "ROOT", first)
    monkeypatch.setattr(runs_manager, "ROOT", first)
    relative = {"python": "env/bin/python", "source_path": "sources"}
    result = client.patch("/api/settings", json={"runtimes": {"libero": {
        "python": str(first / "env/bin/python"), "source_path": "sources"}}})
    assert result.status_code == 200
    assert result.json()["runtimes"]["libero"] == relative
    manager = client.app.state.manager
    assert json.loads((manager.directory / "settings.json").read_text())["runtimes"]["libero"] == relative
    first.rename(second)
    monkeypatch.setattr(platform_api, "ROOT", second)
    monkeypatch.setattr(runs_manager, "ROOT", second)
    assert manager.config()["runtimes"]["libero"] == {k: str(second / v) for k, v in relative.items()}
    assert client.get("/api/settings").json()["runtimes"]["libero"] == relative
    # Old PUT clients persisted absolute interpreter strings, including parent segments.
    legacy = str(second / "sources" / ".." / "env/bin/python")
    (manager.directory / "settings.json").write_text(json.dumps({"runtimes": {"libero": legacy}}))
    assert manager.config()["runtimes"]["libero"] == str(second / "env/bin/python")
    assert client.patch("/api/settings", json={"runtimes": {"libero": {"python": legacy}}}).status_code == 422
    assert client.patch("/api/settings", json={"runtimes": {"libero": {"source_path": "sources"}}}).json()["runtimes"]["libero"] == relative
    cleared = client.patch("/api/settings", json={"runtimes": {"libero": {"python": ""}}})
    assert cleared.json()["runtimes"]["libero"] == {"source_path": "sources"}
    from local_platform import runtimes
    assert runtimes._paths(manager.config())["libero"] == runtimes._paths({})["libero"]
    assert client.patch("/api/settings", json={"runtimes":{"libero":{"source_path":"../outside"}}}).status_code == 422


def test_concurrent_runtime_patches_merge_distinct_fields(client, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    fields = [{"python": sys.executable}, {"source_path": str(tmp_path)}]
    with ThreadPoolExecutor(2) as pool:
        replies = pool.map(lambda field: client.patch("/api/settings", json={"runtimes": {"libero": field}}), fields)
        assert all(response.status_code == 200 for response in replies)
    assert client.get("/api/settings").json()["runtimes"]["libero"] == {"python": installation_path(sys.executable, portable=True), **fields[1]}


def test_settings_preserve_server_owned_sections_without_accepting_client_extras(client, tmp_path, monkeypatch):
    from local_platform.app import api as platform_api
    from local_platform.runs import manager as runs_manager

    project = tmp_path / "checkout"
    python = project / "env/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    monkeypatch.setattr(platform_api, "ROOT", project)
    monkeypatch.setattr(runs_manager, "ROOT", project)
    manager = client.app.state.manager
    path = manager.directory / "settings.json"
    existing = {
        "runtimes": {
            "robocasa": {"python": str(python), "source_path": ""},
            "generation-mujoco": {"python": str(python), "source_path": ""},
        },
        "robotwin_execution": {"binding_path": "/server-owned/robotwin.json", "validation_timeout": 120},
        "robocasa_execution": {"binding_path": "/server-owned/robocasa.json", "validation_timeout": 180},
        "deployment_metadata": {"owner": "local-service", "labels": ["retained", 2]},
    }
    path.write_text(json.dumps(existing), encoding="utf-8")
    request = {"runtimes": {"maniskill": {"python": str(python)}}}
    response = client.put("/api/settings", json=request)
    assert response.status_code == 200
    saved = response.json()
    for name in ("robotwin_execution", "robocasa_execution", "deployment_metadata"):
        assert saved[name] == existing[name]
    assert saved["runtimes"] == {
        "maniskill": {"python": "env/bin/python", "source_path": ""},
        "generation-mujoco": {"python": "env/bin/python", "source_path": ""},
    }
    assert json.loads(path.read_text()) == client.get("/api/settings").json() == saved
    before_rejected_requests = path.read_bytes()
    for name in ("robotwin_execution", "robocasa_execution", "deployment_metadata", "new_server_section"):
        injected = {**request, name: {"binding_path": "/client-injected/binding.json"}}
        assert client.put("/api/settings", json=injected).status_code == 422
    assert client.put("/api/settings", json={"runtimes": {
        "robocasa": {"python": str(python), "binding_path": "/client-injected/binding.json"}
    }}).status_code == 422
    assert path.read_bytes() == before_rejected_requests


def test_restart_marks_interrupted_runs_without_replay(tmp_path):
    store = Store(tmp_path)
    run, _ = store.create(SPEC, {}, None)
    store.update(run["id"], status="running")
    store.recover()
    assert store.get(run["id"])["status"] == "failed"
    assert store.get(run["id"])["result"] is None


@pytest.mark.parametrize("seed", [103, 104, 105, 106, 107, 108])
def test_invalid_worker_provenance_and_episode_identity_are_rejected(client, seed):
    run_id = client.post("/api/runs", json=dict(SPEC, seed=seed)).json()["id"]
    result = wait(client, run_id)
    assert result["status"] == "failed"
    assert result["result"] is None
    assert result["error"]


def test_queued_run_keeps_selected_runtime_after_catalog_change(client):
    first = client.post("/api/runs", json=dict(SPEC, seed=100)).json()["id"]
    wait(client, first, terminal=False)
    queued = client.post("/api/runs", json=SPEC).json()
    original = dict(queued["execution_binding"])
    manager = client.app.state.manager
    backend = manager.inspect()[0][0]["backends"][0]
    backend.update(runtime_id="new-preferred-runtime", python="/missing/new/python", versions={"gymnasium": "changed"})
    client.post(f"/api/runs/{first}/cancel")
    done = wait(client, queued["id"])
    assert done["status"] == "succeeded"
    assert done["execution_binding"] == original
    assert done["result"]["provenance"]["executable"] == original["python"]


def test_metadata_drift_fails_before_starting_worker(client):
    backend = client.app.state.manager.inspect()[0][0]["backends"][0]
    backend["versions"]["gymnasium"] = "0.stale-metadata"
    queued = client.post("/api/runs", json=SPEC).json()
    done = wait(client, queued["id"])
    assert done["status"] == "failed"
    assert "版本已改变" in done["error"]
    assert done["started_at"] is None
    assert not (client.app.state.manager.directory / "runs" / queued["id"] / "result.json").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process-group regression")
def test_cleanup_kills_child_after_session_leader_has_exited():
    child_code = "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print('ready',flush=True); time.sleep(60)"
    leader_code = "import subprocess,sys; p=subprocess.Popen([sys.executable,'-c',sys.argv[1]],stdout=subprocess.PIPE,text=True); p.stdout.readline(); print(p.pid,flush=True)"
    leader = subprocess.Popen([sys.executable, "-c", leader_code, child_code], stdout=subprocess.PIPE, text=True, start_new_session=True)
    try:
        child = int(leader.stdout.readline())
        leader.wait(timeout=5)
        Manager.terminate(leader)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status = Path(f"/proc/{child}/stat")
            if not status.exists() or status.read_text().split()[2] == "Z":
                break
            time.sleep(.02)
        else:
            pytest.fail("descendant survived cleanup after its session leader exited")
    finally:
        try:
            os.killpg(leader.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        leader.wait(timeout=5)
        leader.stdout.close()


def test_retired_model_collection_is_not_mounted_on_platform_app(client):
    assert client.get('/api/model-generation/options').status_code == 404
    # The application's static fallback rejects POST with 405; no API is mounted.
    assert client.post('/api/model-generation/plans', json={}).status_code == 405
    assert client.get('/api/data-asset-versions/missing/rollout-preview').status_code == 404
    paths = client.get('/openapi.json').json()['paths']
    assert '/api/data-asset-versions/{version_id}/rollout-check' in paths
    assert not any(path.startswith('/api/model-generation') for path in paths)


def test_concurrent_idempotent_runs_share_preflight_and_replay_after_drift(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from local_platform.runs.models import RunCreate

    manager = Manager(tmp_path)
    spec = RunCreate(**SPEC)
    started, release = threading.Event(), threading.Event()
    calls = []

    def prepare(request):
        calls.append(request)
        started.set()
        assert release.wait(3)

    monkeypatch.setattr(manager, "prepare", prepare)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(manager.submit, spec, "same-operation")
            assert started.wait(2)
            second = pool.submit(manager.submit, spec, "same-operation")
            release.set()
            run = first.result(timeout=3)
            assert second.result(timeout=3)["id"] == run["id"]
        monkeypatch.setattr(manager, "prepare", lambda *_: pytest.fail("replay performed a fresh preflight"))
        assert manager.submit(spec, "same-operation")["id"] == run["id"]
        assert len(calls) == manager.queue.qsize() == 1
    finally:
        manager.store.db.close()
