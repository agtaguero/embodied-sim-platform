"""CPU checks, including the actual pinned official writer and reader when installed."""
import copy
import json
import sys
import zipfile

import numpy as np
import pytest

from local_platform.data_assets.dataset import iter_episodes, publish_dataset, write_episode
from local_platform.generation.exports import lerobot_python, _run_lerobot
from local_platform.generation.export_identity import code_identity
from local_platform.generation.lerobot_export import inspect_source
from tests.generation.test_generation_dataops import dataset


@pytest.mark.parametrize("exit_code", [0, 3])
def test_direct_export_uses_the_image_reader_and_cleans_its_cache(tmp_path, exit_code):
    from pathlib import Path
    from types import SimpleNamespace
    from local_platform.cluster_pod.handlers import run_handler

    root = tmp_path / "image"
    reader = root / ".runtimes/envs/lerobot-export/bin/python"
    reader.parent.mkdir(parents=True)
    reader.symlink_to(sys.executable)
    module = root / "local_platform/generation"
    module.mkdir(parents=True)
    (module.parent / "__init__.py").touch()
    (module / "__init__.py").touch()
    (module / "lerobot_export.py").write_text("""
import json, os, sys
from pathlib import Path
cache = Path(os.environ["HF_HOME"])
assert cache.is_dir() and os.environ["HF_LEROBOT_HOME"] == str(cache)
assert os.environ["HF_HUB_OFFLINE"] == os.environ["HF_DATASETS_OFFLINE"] == "1"
assert "PYTHONPATH" not in os.environ
(cache / "reader.tmp").write_bytes(b"test")
print(json.dumps([sys.executable, sys.argv[1:], str(cache)]))
""" + f"raise SystemExit({exit_code})\n")
    output = tmp_path / "output"
    output.mkdir()
    original = {"PYTHONPATH": str(tmp_path / "other"), "HF_HOME": str(tmp_path / "unused")}
    context = SimpleNamespace(runtime_root=root, output=output, check=lambda: None,
                              environment=original.copy(), log_bytes=8192)
    invocation = {"arguments": ["--check-runtime"]}
    if exit_code:
        with pytest.raises(RuntimeError, match=r"cli\.lerobot_export exited \(3\)"):
            run_handler("cli.lerobot_export", invocation, context)
    else:
        assert run_handler("cli.lerobot_export", invocation, context)["cleanup_complete"]
    executable, args, cache = json.loads((output / "worker.log").read_bytes())
    assert executable == str(reader) and args == invocation["arguments"]
    assert Path(cache).parent == output and not Path(cache).exists()
    assert context.environment == original and not (tmp_path / "unused").exists()


def test_direct_export_does_not_fall_back_to_the_platform_interpreter(tmp_path):
    from types import SimpleNamespace
    from local_platform.cluster_pod.handlers import run_handler

    context = SimpleNamespace(runtime_root=tmp_path, output=tmp_path, check=lambda: None,
                              environment={}, log_bytes=8192)
    with pytest.raises(ValueError, match="immutable runtime image"):
        run_handler("cli.lerobot_export", {"arguments": ["--check-runtime"]}, context)
    assert not list(tmp_path.iterdir())


def test_missing_reader_evidence_is_specific_to_the_image(tmp_path):
    from types import SimpleNamespace
    from local_platform.generation.exports import reader_capabilities

    root = tmp_path / "image"
    root.mkdir()
    context = SimpleNamespace(runtime_root=root, output=tmp_path, environment={})
    assert reader_capabilities(context)["probe_outcome"] == "interpreter_missing"
    reader = root / ".runtimes/envs/lerobot-export/bin/python"
    reader.parent.mkdir(parents=True)
    reader.symlink_to(tmp_path / "external-runtime")
    result = reader_capabilities(context)
    assert result["available"] is False and "probe_outcome" not in result
    (tmp_path / "external-runtime").symlink_to("external-runtime")
    result = reader_capabilities(context)
    assert result["available"] is False and "probe_outcome" not in result


def test_interrupted_reader_does_not_publish_a_negative_capability(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from local_platform.cluster_pod.handlers import run_handler
    reader = tmp_path / ".runtimes/envs/lerobot-export/bin/python"
    reader.parent.mkdir(parents=True)
    reader.touch()
    monkeypatch.setattr("local_platform.cluster_execution.pod.image_python", lambda path, context: path)
    monkeypatch.setattr("local_platform.generation.exports.subprocess.run", lambda *args, **kw: SimpleNamespace(returncode=-9))
    context = SimpleNamespace(runtime_root=tmp_path, output=tmp_path, environment={}, check=lambda: None)
    with pytest.raises(RuntimeError, match="信号 9"):
        run_handler("dataset.export_capabilities", {}, context)


@pytest.mark.parametrize("exit_code,outcome", [(1, None), (3, "reader_incompatible")])
def test_image_reader_only_marks_its_known_incompatibility(tmp_path, monkeypatch, exit_code, outcome):
    from types import SimpleNamespace
    from local_platform.generation.exports import reader_capabilities
    reader = tmp_path / ".runtimes/envs/lerobot-export/bin/python"
    reader.parent.mkdir(parents=True)
    reader.touch()
    monkeypatch.setattr("local_platform.cluster_execution.pod.image_python", lambda path, context: path)
    monkeypatch.setattr("local_platform.generation.exports.subprocess.run",
                        lambda *args, **kwargs: SimpleNamespace(returncode=exit_code))
    result = reader_capabilities(SimpleNamespace(runtime_root=tmp_path, output=tmp_path, environment={}))
    assert not result["available"] and result.get("probe_outcome") == outcome


@pytest.mark.parametrize("path_kind", ["parent_file", "directory", "cycle"])
def test_unusable_reader_path_has_an_explicit_capability_result(tmp_path, path_kind):
    from types import SimpleNamespace
    from local_platform.generation.exports import reader_capabilities

    reader = tmp_path / ".runtimes/envs/lerobot-export/bin/python"
    reader.parent.parent.mkdir(parents=True)
    if path_kind == "parent_file":
        reader.parent.write_bytes(b"file")
    else:
        reader.parent.mkdir()
        if path_kind == "directory":
            reader.mkdir()
        else:
            reader.symlink_to("second")
            reader.with_name("second").symlink_to(reader.name)
    result = reader_capabilities(SimpleNamespace(runtime_root=tmp_path))
    assert result["available"] is False and result["reason"]
    if path_kind == "cycle":
        assert result["probe_outcome"] == "interpreter_symlink_loop"
    else:
        assert result["probe_outcome"] == "interpreter_missing"


@pytest.mark.native
@pytest.mark.skipif(not lerobot_python().is_file(), reason="Requires the pinned LeRobot export interpreter")
def test_cpu_worker_uses_pinned_writer_and_reader(generation_dataops_store, tmp_path):
    from local_platform.generation import export_worker

    service, _ = generation_dataops_store
    manifest, _, _ = dataset(service)
    target = tmp_path / "published.zip"
    result = export_worker.export({"directory": str(service.dataset_directory("example")),
        "destination": str(target), "request": {"format": "lerobot_v3", "max_wall_seconds": 90},
        "implementation_sha256": export_worker.code_identity(), "lerobot_code_sha256": code_identity()})
    with zipfile.ZipFile(target) as archive:
        report = json.loads(archive.read("provenance/export.json"))
        assert report == result["report"]
        assert report["verified"] and report["dataset_sha256"] == manifest["sha256"]
        assert (report["lerobot_version"], report["codebase_version"], report["frames"]) == ("0.4.4", "v3.0", 2)


@pytest.mark.native
@pytest.mark.skipif(not lerobot_python().is_file(), reason="Requires the pinned LeRobot export interpreter")
def test_export_capabilities_load_official_reader_in_target_runtime(tmp_path):
    from pathlib import Path
    from types import SimpleNamespace
    from local_platform.cluster_pod.handlers import run_handler

    identity = {"image_digest": "worker@sha256:" + "c" * 64, "profile_sha256": "d" * 64}
    context = SimpleNamespace(runtime_root=Path(__file__).resolve().parents[2], output=tmp_path,
                              check=lambda: None, envelope=identity, environment={})
    result = run_handler("dataset.export_capabilities", {}, context)
    assert result["lerobot_v3"] == {"available": True, "version": "0.4.4", "format_version": "v3.0"}
    assert result["cluster"] == identity
    assert not list(tmp_path.iterdir())
    context.runtime_root = tmp_path
    assert not run_handler("dataset.export_capabilities", {}, context)["lerobot_v3"]["available"]


@pytest.mark.native
@pytest.mark.skipif(not lerobot_python().is_file(), reason="Install the pinned independent LeRobot export environment")
@pytest.mark.parametrize("dense", [False, True])
def test_official_v3_export_reads_all_frames_and_preserves_native_contract(generation_dataops_store, tmp_path, dense):
    service, client = generation_dataops_store
    original, arrays, _ = dataset(service, dense=dense)
    options = client.get("/api/datasets/example/export-options").json()
    assert options["lerobot_v3"]["supported"] and options["lerobot_v3"]["available"]
    response = client.post("/api/datasets/example/exports", json={"format": "lerobot_v3"})
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["verification"] == {"lerobot_version": "0.4.4", "episodes": 1, "frames": 2,
                                      "export_code_sha256": code_identity(),
                                      "verified": True, "camera_keys": ["observation.images.rgb", "next.observation.images.rgb"]}
    download = client.get(result["download_url"])
    assert download.status_code == 200 and "application/zip" in download.headers["content-type"]
    archive = tmp_path / "export.zip"
    archive.write_bytes(download.content)
    with zipfile.ZipFile(archive) as zipped:
        zipped.extractall(tmp_path / "readback")
    root = tmp_path / "readback"
    report = json.loads((root / "provenance/export.json").read_text())
    info = json.loads((root / "meta/info.json").read_text())
    assert info["codebase_version"] == "v3.0" and info["total_frames"] == 2 and info["total_episodes"] == 1
    assert report["dataset_sha256"] == original["sha256"]
    assert report["export_code_sha256"] == result["verification"]["export_code_sha256"]
    assert report["episode_provenance"][0]["metadata"]["source_family_id"] == "unit-family"
    assert report["episode_provenance"][0]["metadata"]["split"] == "TRAIN"
    assert report["action_conversion"] == "none"
    if dense:
        assert info["features"]["action.joint"]["shape"] == [15, 2]
        assert info["features"]["action.valid_substeps"]["shape"] == [15]
    assert "privileged_state.privileged" in info["features"]
    assert "observation.privileged" not in info["features"]
    metadata, recovered = next(iter_episodes(root / "provenance/native"))
    assert metadata["T"] == 2
    for key, expected in arrays.items():
        np.testing.assert_array_equal(recovered[key], expected)
        assert recovered[key].dtype == expected.dtype
    assert not list((service.root / "exports").glob("lerobot-*"))


@pytest.mark.parametrize("same_family", [True, False])
def test_lerobot_refuses_cross_split_source_identity(generation_dataops_store, same_family):
    service, _ = generation_dataops_store
    _, arrays, metadata = dataset(service)
    staging = service.root / "split-source"
    paths = [write_episode(staging, "a", arrays, metadata)]
    other = copy.deepcopy(metadata)
    other["split"] = "DEV"
    if not same_family:
        other["source_family_id"] = "renamed-to-hide-identity"
    paths.append(write_episode(staging, "b", arrays, other))
    manifest = publish_dataset(staging, service.datasets, {"id": "mixed", "status": "READY"}, paths)
    with pytest.raises(ValueError, match="同源轨迹"):
        inspect_source(service.dataset_directory(manifest["id"]))


def test_missing_official_environment_is_explicit_and_cannot_publish(generation_dataops_store, monkeypatch):
    service, client = generation_dataops_store
    dataset(service)
    monkeypatch.setenv("SIM_PLATFORM_LEROBOT_PYTHON", str(service.root / "missing-python"))
    assert client.get("/api/datasets/example/export-options").json()["lerobot_v3"]["available"] is False
    assert client.post("/api/datasets/example/exports", json={"format": "lerobot_v3"}).status_code == 503
    assert not list((service.root / "exports").glob("export-*"))


def test_lerobot_rejects_action_transform_and_changed_profiles(generation_dataops_store):
    service, client = generation_dataops_store
    dataset(service)
    assert client.post("/api/datasets/example/exports", json={"format": "lerobot_v3", "action_low": [-1]}).status_code == 422
    dataset(service, "different", profile_change=True)
    options = client.get("/api/datasets/different/export-options").json()
    assert not options["lerobot_v3"]["supported"]
    assert "机器人控制规格" in options["lerobot_v3"]["reasons"][0]


@pytest.mark.native
@pytest.mark.skipif(not lerobot_python().is_file(), reason="Install the pinned independent LeRobot export environment")
def test_official_multi_episode_tasks_precision_and_irregular_time(generation_dataops_store):
    service, client = generation_dataops_store
    _, arrays, metadata = dataset(service)
    arrays["sim_time_ns"] = np.array([0, 50000000, 100000001], dtype=np.int64)
    arrays["command__joint"][0, 0] = 1.000000000000001
    staging = service.root / "multi-source"
    paths = [write_episode(staging, "first", arrays, metadata)]
    second = copy.deepcopy(metadata)
    second["task_id"] = "second-task"
    paths.append(write_episode(staging, "second", arrays, second))
    publish_dataset(staging, service.datasets, {"id": "multi", "status": "READY"}, paths)
    result = client.post("/api/datasets/multi/exports", json={"format": "lerobot_v3"})
    assert result.status_code == 201, result.text
    assert result.json()["verification"]["episodes"] == 2
    assert result.json()["verification"]["frames"] == 4


def test_official_worker_failure_cleans_temporary_files_and_releases_lease(generation_dataops_store, monkeypatch):
    service, client = generation_dataops_store
    dataset(service)
    # Select an existing regular file; the subprocess is replaced below.
    monkeypatch.setattr("local_platform.generation.exports.lerobot_python", lambda: service.dataset_directory("example") / "manifest.json")
    service.manager.compute_lock.configure(4, [], task_cpu_slots=2)
    def failed(command, work, environment, lease, log, **kwargs):
        assert environment["CUDA_VISIBLE_DEVICES"] == ""
        assert environment["HF_HUB_OFFLINE"] == "1"
        assert environment["OMP_NUM_THREADS"] == "2"
        assert lease.cpu_slots == 2 and len(lease.pass_fds) == 2
        log.write("official readback mismatch")
        return 1
    monkeypatch.setattr("local_platform.generation.exports._run_lerobot", failed)
    result = client.post("/api/datasets/example/exports", json={"format": "lerobot_v3"})
    assert result.status_code == 422 and "official readback mismatch" in result.text
    assert not list((service.root / "exports").iterdir())
    assert service._export_leases == {}
    assert service.manager.compute_lock.snapshot()["cpu_used"] == 0


def test_cancelled_export_reaps_child_before_releasing_cpu_lease(execution_capacity, tmp_path):
    from fastapi import HTTPException
    from local_platform.native.processes import _read_registry, _live_group
    lease = execution_capacity.claim("dataset_export", "cancelled-export", mode="cpu_shared")
    with (tmp_path / "log.txt").open("w") as log:
        with pytest.raises(HTTPException, match="导出已取消"):
            with lease:
                _run_lerobot([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path,
                             lease.child_environment(), lease, log, cancelled=lambda: True, max_wall_seconds=30)
    registry = _read_registry(tmp_path / "processes.json")
    assert all(not _live_group(identity) for identity in registry["processes"])
    assert execution_capacity.snapshot()["cpu_used"] == 0


@pytest.mark.native
@pytest.mark.skipif(not lerobot_python().is_file(), reason='Install the pinned independent LeRobot export environment')
def test_official_export_keeps_successful_partial_dataset_and_quantity_shortfall(generation_dataops_store, tmp_path):
    service, client = generation_dataops_store
    _, arrays, metadata = dataset(service)
    staging = service.root/'partial-source'
    relative = write_episode(staging, 'success', arrays, metadata)
    original = publish_dataset(staging, service.datasets, {
        'id':'partial', 'status':'PARTIAL', 'target_episodes':10,
        'quality_origin':'native_generation', 'native_success_verified':True}, [relative])
    options = client.get('/api/datasets/partial/export-options').json()
    assert options['lerobot_v3']['supported']
    response = client.post('/api/datasets/partial/exports', json={'format':'lerobot_v3'})
    assert response.status_code == 201, response.text
    assert response.json()['verification']['episodes'] == 1
    assert response.json()['verification']['verified']
    payload = client.get(response.json()['download_url']).content
    archive = tmp_path/'partial.zip';archive.write_bytes(payload)
    with zipfile.ZipFile(archive) as zipped:
        preserved = json.loads(zipped.read('provenance/native/manifest.json'))
    assert preserved == original
    assert preserved['status'] == 'PARTIAL'
    assert preserved['accepted_episodes'] == 1 and preserved['target_episodes'] == 10
    assert service.dataset('partial')['sha256'] == original['sha256']


def test_unconfirmed_writer_cleanup_is_reported_instead_of_masked(execution_capacity, tmp_path, monkeypatch):
    import subprocess
    from local_platform.generation.exports import ExportCleanupPending
    from local_platform.native import processes
    original = processes.OwnedProcesses.close

    def close_then_time_out(self):
        original(self)
        raise subprocess.TimeoutExpired("writer", 10)

    monkeypatch.setattr(processes.OwnedProcesses, "close", close_then_time_out)
    lease = execution_capacity.claim("dataset_export", "pending-export", mode="cpu_shared")
    with (tmp_path / "log.txt").open("w") as log:
        with pytest.raises(ExportCleanupPending):
            with lease:
                _run_lerobot([sys.executable, "-c", "pass"], tmp_path, lease.child_environment(), lease, log,
                             cancelled=lambda: False, max_wall_seconds=30)


def test_export_workspace_is_kept_while_writer_cleanup_is_unconfirmed(generation_dataops_store, monkeypatch):
    from local_platform.generation.exports import ExportCleanupPending
    service, client = generation_dataops_store
    dataset(service)
    monkeypatch.setattr("local_platform.generation.exports.lerobot_python", lambda: service.dataset_directory("example") / "manifest.json")

    def pending(command, work, environment, lease, log, **kwargs):
        (work / "processes.json.receipt-pending").write_text("supervisor still running")
        raise ExportCleanupPending()

    monkeypatch.setattr("local_platform.generation.exports._run_lerobot", pending)
    result = client.post("/api/datasets/example/exports", json={"format": "lerobot_v3"})
    assert result.status_code == 503 and "尚未确认退出" in result.text
    [work] = (service.root / "exports").glob("lerobot-*")
    assert (work / "processes.json.receipt-pending").is_file()
