"""Controller projection of native outputs with no room for a replica cache."""
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from local_platform.cluster_execution import native_adapter, runner
from local_platform.cluster_execution.artifact_store.sealed_files import SealedFiles
from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA, file_identity
from .test_dataset_transfer import OfflineVersions


@pytest.fixture
def cold_native_result(tmp_path, monkeypatch):
    root, output = tmp_path / "worker", tmp_path / "controller"
    names = {"execution-preflight.json": b"{}", "native/processes.json": b"{}",
             "native/policy.log": b"started", "native/one/media.json": b'{"status":"complete"}'}
    rows = []
    for name, data in names.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
        rows.append({"path": name, **file_identity(path)})
    versions = OfflineVersions()
    manifest = {"files": rows, "sha256": "d" * 64}
    sealed = SealedFiles(versions, versions.seal(root, manifest))
    profile = SimpleNamespace(id="single", sha256="a" * 64, image="fixture@sha256:" + "b" * 64)
    envelope = dict(profile_sha256=profile.sha256, image_digest=profile.image, payload=dict(schema=OBJECT_SCHEMA))
    attempt = dict(attempt_id="attempt-1", scope="native", run_id="run-1", state="succeeded", pod_uid="pod-1",
                   cleanup_complete=True, fencing_token=1, envelope=envelope,
                   result=dict(output_directory=str(root), artifact_ref="fixed-revision"))
    store = SimpleNamespace(list=lambda: [attempt], get=lambda _: attempt, lock=nullcontext(),
                            latest_for_run=lambda *_: attempt)
    files = Mock()
    executor = SimpleNamespace(store=store, configuration=SimpleNamespace(artifact_backend="s3"),
                               artifacts=SimpleNamespace(domain_files=files))
    cluster = SimpleNamespace(executor=executor, profile_for_model=lambda *_: profile)
    service = SimpleNamespace(store=Mock(), source="maniskill_native", manager=SimpleNamespace(models={}))
    clip = root / "native/one/media.json"
    media = {"path": str(clip), **file_identity(clip)}
    result = {"native_result": {"episodes": [{"media": {"manifest": media}}],
                                "logs": [{"path": str(root / "native/policy.log"), "size_bytes": 7}]}}

    def wait(handle, **kwargs):
        return runner.VerifiedRemoteResult(handle, attempt, result, None, manifest, _objects=sealed)

    monkeypatch.setattr(runner.RemoteHandle, "wait", wait)
    value = dict(cluster=dict(profile_id=profile.id, profile_sha256=profile.sha256, image_digest=profile.image,
                              preflight_request={}))
    args = (cluster, service, {"id": "run-1"}, value, {}, output, lambda: False)
    return SimpleNamespace(versions=versions, projection=media, files=files, args=args, output=output, root=root,
                           sealed=sealed, data=names)


def test_uncached_native_output_is_promoted_and_projected_in_a_single_read(cold_native_result):
    case = cold_native_result
    result, verified = native_adapter.execute_native(*case.args)
    with verified:
        assert case.versions.reads == [(key, "published") for key in case.data if key != "native/processes.json"]
        assert case.sealed.scratch is None
        manifest = result["episodes"][0]["media"]["manifest"]
        assert Path(manifest["path"]) == case.output / "one/media.json"
        assert Path(result["logs"][0]["path"]).read_bytes() == case.data["native/policy.log"]
        assert not (case.output / "processes.json").exists()
        assert result["remote_execution"]["pod_uid"] == "pod-1"
        assert case.files.bind.call_count == 3
        for call in case.files.bind.call_args_list:
            path, ref, name, checksum = call.args
            assert ref == "fixed-revision"
            assert checksum == sha256(path.read_bytes()).hexdigest()
            assert path.read_bytes() == case.versions.bodies[name, "published"]


@pytest.mark.parametrize("fault", ["length", "checksum", "skipped", "missing", "tamper"])
def test_projection_rejects_unpublished_or_inconsistent_native_files(cold_native_result, fault):
    case = cold_native_result
    if fault == "length":
        case.projection["size_bytes"] += 1
    elif fault == "checksum":
        case.projection["sha256"] = "0" * 64
    elif fault == "tamper":
        key = "native/one/media.json", "published"
        case.versions.bodies[key] = b"x" * len(case.versions.bodies[key])
    else:
        name = "processes.json" if fault == "skipped" else "missing"
        case.projection.update(path=str(case.root / "native" / name), size_bytes=2, sha256=sha256(b"{}").hexdigest())
    with pytest.raises(ValueError, match="Native artifact|Stored artifact checksum"):
        native_adapter.execute_native(*case.args)
    if fault == "tamper":
        assert not (case.output / "one/media.json").exists()
        assert not any(c.args[2] == "native/one/media.json" for c in case.files.bind.call_args_list)
    assert case.sealed.scratch is None
