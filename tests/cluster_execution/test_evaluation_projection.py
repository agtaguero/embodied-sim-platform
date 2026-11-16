from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.artifacts import canonical, digest
from local_platform.runs import cluster as evaluation
from local_platform.runs.manager import Manager


def context(tmp_path):
    return SimpleNamespace(output=tmp_path, runtime_root=tmp_path,
        envelope={"run_id": "run", "image_digest": "image@sha256:" + "a" * 64,
                  "profile_sha256": "b" * 64, "profile_id": "gpu", "deadline_seconds": 600},
        environment={"SIM_PLATFORM_MEMORY_MIB": "512"}, log_bytes=1024,
        check=lambda: None, cancelled=lambda: False, report=lambda _: None)


def document(tmp_path, ctx, binding):
    value = {"schema": "cluster-evaluation-invocation.v1",
        "cluster": {"image_digest": ctx.envelope["image_digest"], "profile_sha256": ctx.envelope["profile_sha256"],
                    "binding_sha256": digest(binding)},
        "run": {"id": "run", "status": "queued", "benchmark_id": "maniskill", "task_id": "PushCube-v1",
                "backend_id": "sapien", "purpose": "environment_smoke_test", "max_wall_seconds": 600,
                "execution_binding": {"python": "/old/host/python"}, "_command_prefix": ["/old/host/python"]}}
    path = tmp_path / "input.json"
    path.write_bytes(canonical(value))
    return path, value


def test_complete_policy_and_environment_share_memory_projection_and_preserve_original(tmp_path, monkeypatch):
    ctx = context(tmp_path)
    binding = {"python": "/image/python", "versions": {"test": "1"}}
    path, original = document(tmp_path, ctx, binding)
    monkeypatch.setattr(evaluation, "_prepare", lambda *a, **kw: binding)
    calls = []
    @contextmanager
    def policy(manager, run_id):
        calls.append(("policy", manager.directory, run_id))
        folder = manager.directory / "runs" / run_id
        folder.mkdir(parents=True)
        for name in ("policy-private.json", "policy-client-private.json", "policy-ready-private.json"):
            (folder / name).write_text("secret")
        yield folder / "policy-client-private.json"
        calls.append(("reaped", manager.directory, run_id))
    def execute(manager, run_id, config):
        assert config.parent == manager.directory / "runs" / run_id
        assert manager.store.get(run_id, private=True)["_command_prefix"] == ["/image/python", "-u", "-m", "local_platform.worker"]
        assert manager.execution_fds(run_id) == ()
        manager.store.update(run_id, status="succeeded", result={"real_result": True})
    monkeypatch.setattr(Manager, "policy_session", policy)
    monkeypatch.setattr(Manager, "execute_environment", execute)
    result = evaluation.run_evaluation({"document": str(path)}, ctx)
    assert result["run"]["result"] == {"real_result": True}
    assert [row[0] for row in calls] == ["policy", "reaped"]
    assert not list((tmp_path / "runs/run").glob("*-private.json"))
    assert json.loads(path.read_bytes()) == original
    assert json.loads((tmp_path / "execution-binding.json").read_bytes()) == binding


def test_new_pod_rejects_changed_runtime_before_policy_start(tmp_path, monkeypatch):
    ctx = context(tmp_path)
    path, _ = document(tmp_path, ctx, {"python": "/image/python", "versions": {}})
    monkeypatch.setattr(evaluation, "_prepare", lambda *a, **kw: {"python": "/changed/python", "versions": {}})
    monkeypatch.setattr(Manager, "policy_session", lambda *_: pytest.fail("Changed identity started policy"))
    with pytest.raises(ValueError, match="identity changed"):
        evaluation.run_evaluation({"document": str(path)}, ctx)


def test_projection_never_constructs_sqlite_managers_and_checks_allocation(tmp_path, monkeypatch):
    monkeypatch.setattr(Manager, "__init__", lambda *_: pytest.fail("Pod constructed controller SQLite manager"))
    ctx = context(tmp_path)
    projected = evaluation.manager_projection({"id": "run", "status": "queued"}, ctx)
    assert projected.execution_environment("run", {"SIM_PLATFORM_MEMORY_MIB": "1"})["SIM_PLATFORM_MEMORY_MIB"] == "512"
    with pytest.raises(ValueError, match="assigned run"):
        projected.store.get("another-run")
    with pytest.raises(ValueError, match="wall time"):
        evaluation._prepare({"max_wall_seconds": 601}, ctx)


def test_managed_external_host_surrounds_refreeze_policy_and_simulator(tmp_path, monkeypatch):
    from local_platform.model_entry import cluster as external_models
    ctx = context(tmp_path)
    binding = {"python": "/image/python", "versions": {}}
    path, _ = document(tmp_path, ctx, binding)
    active, sequence = [], []
    projection = SimpleNamespace()
    @contextmanager
    def host(file, context):
        assert file == "external.json" and context is ctx
        active.append(True); sequence.append("host_started")
        try:
            yield projection
        finally:
            active.clear(); sequence.append("host_reaped")
    def prepare(spec, context, qualification_file, *, external_projection):
        assert active and qualification_file is None and external_projection is projection
        sequence.append("fresh_binding")
        return binding
    @contextmanager
    def policy(manager, run_id):
        assert active and manager.models is projection
        sequence.append("policy")
        yield None
    def execute(manager, run_id, config):
        assert active
        sequence.append("simulator")
        manager.store.update(run_id, status="succeeded", result={"test": True})
    monkeypatch.setattr(external_models, "evaluation_projection", host)
    monkeypatch.setattr(evaluation, "_prepare", prepare)
    monkeypatch.setattr(Manager, "policy_session", policy)
    monkeypatch.setattr(Manager, "execute_environment", execute)
    result = evaluation.run_evaluation({"document": str(path), "external_file": "external.json",
        "external_settings": {"config_path": "config/model.json"}}, ctx)
    assert result["status"] == "succeeded" and not active
    assert sequence == ["host_started", "fresh_binding", "policy", "simulator", "host_reaped"]
