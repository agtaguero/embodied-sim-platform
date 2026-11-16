"""HTTP artifact contract for completed semantic traces; no simulator is run."""
import hashlib

import pytest

from local_platform.runs.models import RunCreate

from local_platform.app.factory import create_app
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def artifact(tmp_path):
    app = create_app(tmp_path / "data")
    with authenticated_client(app) as client:
        manager = app.state.manager
        spec = RunCreate(benchmark_id="libero", task_id="transport-only-fixture", backend_id="mujoco",
                         purpose="model_evaluation", model_id="transport-only-model", policy_id="registered_model",
                         episodes=1, max_steps=1, capture_mode="none").model_dump()
        # Persist a download fixture directly. It is never enqueued
        # or represented as model/simulator validation evidence.
        run, _ = manager.store.create(spec, {}, None)
        directory = manager.directory / "runs" / run["id"]
        directory.mkdir(parents=True)
        path = directory / "policy-actions.jsonl"
        content = b'{"test_only":"semantic artifact transport","schema_version":"robot-action.v1"}\n'
        path.write_bytes(content)
        trace = {"file": path.name, "schema": "model-executed-actions.v3", "row_count": 1,
                 "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        yield client, manager.store, run["id"], path, content, trace


@pytest.mark.parametrize("schema", ["libero-executed-actions.v1", "model-executed-actions.v3"])
def test_downloads_completed_current_and_historical_trace_bytes(artifact, schema):
    client, store, run_id, _, content, trace = artifact
    trace["schema"] = schema
    store.update(run_id, status="succeeded", result={"provenance": {"action_trace": trace}})
    response = client.get(f"/api/runs/{run_id}/artifacts/policy-actions.jsonl")
    assert response.status_code == 200
    assert response.content == content
    assert hashlib.sha256(response.content).hexdigest() == trace["sha256"]
    assert len(response.content) == trace["size_bytes"]
    assert response.headers["content-type"] == "application/x-ndjson"
    assert response.headers["content-disposition"] == f'attachment; filename="{run_id}-policy-actions.jsonl"'
    assert "immutable" in response.headers["cache-control"]


@pytest.mark.parametrize("status", ["queued", "running", "failed", "cancelled"])
def test_incomplete_semantic_trace_is_not_downloadable(artifact, status):
    client, store, run_id, _, _, trace = artifact
    store.update(run_id, status=status, result={"provenance": {"action_trace": trace}})
    assert client.get(f"/api/runs/{run_id}/artifacts/policy-actions.jsonl").status_code == 404


@pytest.mark.parametrize("change", ["size", "digest", "content", "schema", "file", "symlink", "budget"])
def test_semantic_download_preserves_content_identity_and_path_guards(artifact, monkeypatch, change):
    client, store, run_id, path, content, trace = artifact
    if change == "size": trace["size_bytes"] += 1
    elif change == "digest": trace["sha256"] = "0" * 64
    elif change == "content": path.write_bytes(b"X" + content[1:])  # Same length, different digest.
    elif change == "schema": trace["schema"] = "unregistered-actions.v9"
    elif change == "file": trace["file"] = "another.jsonl"
    elif change == "symlink":
        other = path.with_name("not-an-artifact.log")
        other.write_bytes(content)
        path.unlink()
        path.symlink_to(other)
    else:
        monkeypatch.setattr("local_platform.evaluation.limits.MAX_ACTION_TRACE_BYTES", len(content) - 1)
    store.update(run_id, status="succeeded", result={"provenance": {"action_trace": trace}})
    assert client.get(f"/api/runs/{run_id}/artifacts/policy-actions.jsonl").status_code == 404
