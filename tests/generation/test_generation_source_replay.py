import copy
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from local_platform.generation import source_replay as module


def test_physx_identity_reads_bytes_instead_of_reusing_cached_digest(tmp_path, monkeypatch):
    library = tmp_path / ".runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so"
    library.parent.mkdir(parents=True)
    library.write_bytes(b"first library bytes")
    first = module.physx_library_identity(tmp_path)
    monkeypatch.setattr(module, "_cached_hash", lambda *args: first["sha256"])
    timestamps = library.stat()
    library.write_bytes(b"other library bytes")
    os.utime(library, ns=(timestamps.st_atime_ns, timestamps.st_mtime_ns))
    second = module.physx_library_identity(tmp_path)
    assert first["size_bytes"] == second["size_bytes"]
    assert first["sha256"] != second["sha256"]


@pytest.fixture
def installed(tmp_path, monkeypatch):
    directory = tmp_path / ".local-data/source-replay/unit"
    directory.mkdir(parents=True)
    h5 = directory / "trajectory.h5"
    with h5py.File(h5, "w") as data:
        for index in (0, 2):
            group = data.create_group(f"traj_{index}")
            group.create_dataset("actions", data=np.zeros((2, 4), np.float32))
            group.create_group("env_states").create_dataset("state", data=np.zeros((3, 5)))
    metadata = {"env_info": {"env_id": "Unit-v1", "env_kwargs": {"control_mode": "pd_ee_delta_pos"}},
                "episodes": [{"episode_id": i, "elapsed_steps": 2, "episode_seed": 123 + i,
                              "control_mode": "pd_ee_delta_pos", "reset_kwargs": {}, "success": True} for i in (0, 2)]}
    (directory / "trajectory.json").write_text(json.dumps(metadata))
    source = {"id": "unit", "benchmark_id": "maniskill", "task_id": "Unit-v1", "robot_id": "panda",
              "control_mode": "pd_ee_delta_pos", "sha256": "a" * 64,
              "files": {p.name: {"sha256": module.file_hash(p), "size_bytes": p.stat().st_size}
                        for p in directory.iterdir()}}
    monkeypatch.setattr(module, "definitions", lambda: [source])
    manifest = {"source": source, "episodes": module.inspect_source(source, directory)}
    (directory / "manifest.json").write_text(json.dumps(manifest))
    return tmp_path, directory, source


def make_spec(root, source):
    identity = module.source_identity(source["id"], root)
    return {"execution": {"official_source": identity, "runtime_root": str(root)},
            "recipe": {**{key: source[key] for key in ("task_id", "benchmark_id", "robot_id", "control_mode")},
                       "method": "SOURCE_REPLAY"}, "request": {"seed": 0, "max_candidates": 2}}


def test_source_checksum_and_frozen_episode_index_checked(installed):
    root, directory, source = installed
    spec = make_spec(root, source)
    assert module.verify_source(spec) == spec["execution"]["official_source"]
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["episodes"][0]["seed"] += 1
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="index differs"):
        module.verify_source(spec)


def test_source_mutation_is_not_hidden_by_hash_cache(installed):
    root, directory, source = installed
    spec = make_spec(root, source)
    path = directory / "trajectory.json"
    text = path.read_text()
    path.write_text(text.replace("Unit-v1", "Unit-v2"))
    with pytest.raises(ValueError, match="checksum differs"):
        module.verify_source(spec)


def test_selected_catalog_rechecks_actual_source_bytes_and_keeps_gate(installed, monkeypatch):
    from local_platform.generation import catalog, source_replay_maniskill_layouts
    from local_platform.runners import maniskill
    root, directory, source = installed
    monkeypatch.setattr(catalog, "runtime_root", lambda: root)
    monkeypatch.setattr(catalog, "_runtime", lambda *args: {
        "python": "/fixed/python", "available": True, "reason": "",
        "maniskill_package_asset_root": "/fixed/assets", "versions": {"numpy": "1.26.4"}})
    monkeypatch.setattr(module, "physx_library_identity", lambda root: {"sha256": "fixed"})
    monkeypatch.setattr(source_replay_maniskill_layouts, "robot_asset_identity", lambda *args, **kwargs: {"sha256": "fixed"})
    monkeypatch.setattr(maniskill, "task_metadata", lambda task: {})
    monkeypatch.setattr(maniskill, "missing_assets", lambda *args: [])
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    recipe_id = "maniskill.Unit-v1.source_replay.v1"
    first = catalog.get_catalog(recipe_ids=[recipe_id])["items"][0]
    assert first["source_episode_count"] == 2 and not first["available"]
    monkeypatch.setattr(catalog, "_evidence", lambda: {recipe_id: {
        "status": "passed", "identity_sha256": first["identity_sha256"], "accepted_episodes": 20}})
    assert catalog.get_catalog(recipe_ids=[recipe_id])["items"][0]["available"]
    path = directory / "trajectory.json"
    before = path.stat()
    path.write_text(path.read_text().replace("Unit-v1", "Unit-v2"))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    # Both default cached metadata and explicit refresh still hash source bytes.
    for refresh in (False, True):
        changed = catalog.get_catalog(recipe_ids=[recipe_id], refresh=refresh)["items"][0]
        assert not changed["available"] and "checksum differs" in changed["reason"]


def test_file_verification_allows_read_atime_but_rejects_content_change(installed, monkeypatch):
    _, directory, source = installed
    path = directory / "trajectory.json"
    original = module.file_hash
    before = path.stat()
    # Force a stale access time so relatime filesystems update it on this read.
    os.utime(path, ns=(0, before.st_mtime_ns))
    assert module.checked_file(path, source["files"][path.name], fresh=True)["sha256"] == original(path)
    def mutate_during_hash(value):
        digest = original(value)
        content = Path(value).read_text()
        Path(value).write_text(content.replace("Unit-v1", "Unit-v2"))
        return digest
    from local_platform.data_assets import source_integrity
    monkeypatch.setattr(source_integrity, "file_hash", mutate_during_hash)
    with pytest.raises(ValueError, match="changed during verification"):
        module.checked_file(path, source["files"][path.name], fresh=True)


def test_source_family_is_stable_across_job_seed_and_release(installed):
    root, _, source = installed
    first = make_spec(root, source)
    second = copy.deepcopy(first)
    second["request"]["seed"] = 1
    second["recipe"]["release"] = "next"
    assert module.source_family(first, 0) == module.source_family(second, 1)
    assert module.source_family(first, 0) != module.source_family(first, 1)
    with pytest.raises(ValueError, match="cannot repeat"):
        module.selected_episode(first, 2)


def test_source_rejects_arbitrary_task_controller_and_excess_budget(installed):
    root, _, source = installed
    for field, value in (("task_id", "other"), ("control_mode", "other"), ("method", "DEMO_AUGMENT")):
        spec = make_spec(root, source)
        spec["recipe"][field] = value
        with pytest.raises(ValueError):
            module.verify_source(spec)
    spec = make_spec(root, source)
    spec["request"]["max_candidates"] = 3
    with pytest.raises(ValueError, match="exceeds"):
        module.verify_source(spec)
    with pytest.raises(ValueError, match="Unregistered"):
        module.definition("https://arbitrary.example/script.py")


def test_independent_replay_audit_rejects_modified_published_actions(installed, monkeypatch):
    import importlib.util
    from local_platform.data_assets import dataset as dataset
    root, _, source = installed
    spec = make_spec(root, source)
    location = Path(__file__).resolve().parents[2] / "scripts/validation/validate_source_replay.py"
    loaded_spec = importlib.util.spec_from_file_location("source_replay_audit", location)
    audit_module = importlib.util.module_from_spec(loaded_spec)
    loaded_spec.loader.exec_module(audit_module)
    manifest = {"execution": spec["execution"], "native_success_verified": True, "split": "TRAIN",
                "accepted_episodes": 1, "sha256": "dataset-digest"}
    metadata = {"provenance": {"source_episode": "traj_0", "source_sha256": source["sha256"]},
                "source_family_id": module.source_family(spec, 0), "split": "TRAIN", "candidate_id": "candidate-000000"}
    arrays = {"command__environment_action": np.zeros((2, 4), np.float32), "obs__qpos": np.zeros((3, 7))}
    monkeypatch.setattr(dataset, "read_manifest", lambda path: manifest)
    monkeypatch.setattr(dataset, "iter_episodes", lambda path, manifest: iter([(metadata, arrays)]))
    assert audit_module.audit(root)["exact_original_commands"] == 2
    arrays["command__environment_action"][0, 0] = .01
    with pytest.raises(ValueError, match="commands differ"):
        audit_module.audit(root)


@pytest.mark.parametrize("kind", ["external", "soft", "virtual", "raw"])
def test_hdf5_rejects_indirect_file_access(tmp_path, kind):
    with h5py.File(tmp_path / "source.h5", "w") as data:
        if kind == "external":
            data["bad"] = h5py.ExternalLink("secret.h5", "/data")
        elif kind == "soft":
            data["bad"] = h5py.SoftLink("/missing")
        elif kind == "virtual":
            layout = h5py.VirtualLayout(shape=(5,), dtype="f")
            layout[:] = h5py.VirtualSource("secret.h5", "data", shape=(5,))
            data.create_virtual_dataset("bad", layout)
        else:
            data.create_dataset("bad", (5,), external=[("secret.raw", 0, h5py.h5f.UNLIMITED)])
        with pytest.raises(ValueError, match="external"):
            module.validate_hdf5_links(data)


def test_json_manifest_is_bounded(installed):
    root, directory, source = installed
    (directory / "manifest.json").write_text(" " * (4 * 1024**2 + 1))
    with pytest.raises(ValueError, match="oversized"):
        module.source_identity(source["id"], root)


class Response(io.BytesIO):
    def __init__(self, payload, status, headers):
        super().__init__(payload)
        self.status, self.headers = status, headers


def test_download_resumes_short_read_and_keeps_exact_bytes(monkeypatch):
    requests = []
    def open_url(request, timeout):
        requests.append(request.headers["Range"])
        if len(requests) == 1:
            return Response(b"abc", 200, {})
        return Response(b"defgh", 206, {"Content-Range": "bytes 3-7/8"})
    monkeypatch.setattr(module.urllib.request, "urlopen", open_url)
    out = io.BytesIO()
    module.download_source({"url": "https://official.example/fixed", "size_bytes": 8}, out)
    assert out.getvalue() == b"abcdefgh"
    assert requests == ["bytes=0-7", "bytes=3-7"]


def test_download_refuses_wrong_range_and_bounds_retries(monkeypatch):
    monkeypatch.setattr(module.urllib.request, "urlopen", lambda *a, **k: Response(b"abc", 206, {"Content-Range": "bytes 2-4/8"}))
    with pytest.raises(ValueError, match="unexpected byte range"):
        module.download_source({"url": "https://official.example/fixed", "size_bytes": 8}, io.BytesIO())
    calls = []
    def empty(*args, **kwargs):
        calls.append(1)
        return Response(b"", 200, {})
    monkeypatch.setattr(module.urllib.request, "urlopen", empty)
    with pytest.raises(ValueError, match="budget"):
        module.download_source({"url": "https://official.example/fixed", "size_bytes": 8}, io.BytesIO())
    assert len(calls) == 8


def test_download_refuses_changed_etag_between_ranges(monkeypatch):
    replies = iter([Response(b"abc", 200, {"ETag": '"fixed"'}),
                    Response(b"defgh", 206, {"Content-Range": "bytes 3-7/8", "ETag": '"changed"'})])
    monkeypatch.setattr(module.urllib.request, "urlopen", lambda *a, **k: next(replies))
    with pytest.raises(ValueError, match="ETag changed"):
        module.download_source({"url": "https://official.example/fixed", "size_bytes": 8}, io.BytesIO())


def test_parallel_download_reassembles_validated_ranges(monkeypatch):
    payload = b"abcdefghij"
    def open_url(request, timeout):
        start, end = map(int, request.headers["Range"].removeprefix("bytes=").split("-"))
        return Response(payload[start:end + 1], 206, {"Content-Range": f"bytes {start}-{end}/10", "ETag": '"fixed"'})
    monkeypatch.setattr(module.urllib.request, "urlopen", open_url)
    out = io.BytesIO()
    module.download_source_parallel({"url": "https://official.example/fixed", "size_bytes": 10}, out, chunk_bytes=3)
    assert out.getvalue() == payload


def test_parallel_download_rejects_ignored_range(monkeypatch):
    monkeypatch.setattr(module.urllib.request, "urlopen", lambda *a, **k: Response(b"abcdefgh", 200, {}))
    with pytest.raises(ValueError, match="parallel byte range"):
        module.download_source_parallel({"url": "https://official.example/fixed", "size_bytes": 8}, io.BytesIO(), chunk_bytes=3)


def test_plan_blocks_source_overbooking_and_cross_split_before_gpu(installed, execution_capacity):
    from fastapi import HTTPException
    from local_platform.data_assets.dataset import atomic_json
    from local_platform.generation_control.service import GenerationService
    root, _, source = installed
    spec = make_spec(root, source)
    recipe = {**spec["recipe"], "id": "unit-source", "available": True, "provider": "unit",
              "identity_sha256": "fixed", "execution": {**spec["execution"], "python": sys.executable}}
    manager = SimpleNamespace(directory=root / "control", compute_lock=execution_capacity)
    service = GenerationService(manager, lambda: {"items": [recipe], "coverage": []})
    request = {"recipe_id": "unit-source", "max_candidates": 2, "seed": 0}
    assert service.create_plan({**request, "max_candidates": 3})["status"] == "BLOCKED"
    plan = service.create_plan(request)
    assert plan["status"] == "READY"
    family = module.source_family(spec, 0)
    atomic_json(service.root / "source-families.json", {family: "DEV"})
    assert service.create_plan(request)["status"] == "BLOCKED"
    with pytest.raises(HTTPException) as exc:
        service._verify_plan(plan)
    assert exc.value.status_code == 409
    assert not service.list_jobs()["items"]


@pytest.mark.parametrize("namespace", ["libero", "chiliocosm"])
def test_libero_model_relocation_preserves_physics_and_rejects_escape(tmp_path, namespace):
    from local_platform.generation.libero_shared.replay import relocate_model_assets
    import xml.etree.ElementTree as ET
    libero, robosuite = tmp_path / "libero-assets", tmp_path / "robosuite-assets"
    libero.mkdir(); robosuite.mkdir()
    (libero / "bowl.stl").write_bytes(b"native-mesh")
    xml = f'<mujoco><compiler meshdir="meshes/"/><option timestep="0.002"/><asset><mesh file="/old/{namespace}/assets/bowl.stl"/></asset></mujoco>'
    result = ET.fromstring(relocate_model_assets(xml, libero, robosuite))
    assert result.find("option").get("timestep") == "0.002"
    assert result.find("asset/mesh").get("file") == str(libero / "bowl.stl")
    assert result.find("compiler").get("meshdir") == str(libero)
    with pytest.raises(ValueError, match="outside"):
        relocate_model_assets('<mujoco><asset><mesh file="/outside/secret.stl"/></asset></mujoco>', libero, robosuite)
    with pytest.raises(ValueError, match="escapes"):
        relocate_model_assets('<mujoco><asset><mesh file="/old/libero/assets/../secret.stl"/></asset></mujoco>', libero, robosuite)


def test_libero_legacy_metadata_stays_bound_to_exact_native_task(tmp_path, monkeypatch):
    from local_platform.runners import libero
    monkeypatch.setattr(libero, "resolve_task", lambda key: {"bddl_sha256": "native-task-digest"})
    binding = {"bddl_file_name": "libero/task.bddl", "legacy_bddl_file_name": "chiliocosm/old_task.bddl",
               "tag": "libero-v1", "problem_info": {"language_instruction": "fixed task"},
               "native_bddl_sha256": "native-task-digest"}
    source = {"benchmark_id": "libero", "task_id": "unit", "source_task_binding": binding}
    with h5py.File(tmp_path / "trajectory.h5", "w") as data:
        group = data.create_group("data")
        group.attrs.update(bddl_file_name=binding["bddl_file_name"], tag=binding["tag"],
                           problem_info=json.dumps(binding["problem_info"]),
                           env_args=json.dumps({"bddl_file": binding["legacy_bddl_file_name"],
                                               "env_kwargs": {"bddl_file_name": binding["legacy_bddl_file_name"]}}))
        demo = group.create_group("demo_0")
        demo.create_dataset("actions", data=np.zeros((2, 7)))
        demo.create_dataset("states", data=np.zeros((2, 92)))
        demo.attrs["model_file"] = "<mujoco/>"
    assert module.inspect_source(source, tmp_path) == [{"key": "demo_0", "steps": 2}]
    with h5py.File(tmp_path / "trajectory.h5", "a") as data:
        data["data"].attrs["bddl_file_name"] = "libero/another_task.bddl"
    with pytest.raises(ValueError, match="task metadata differs"):
        module.inspect_source(source, tmp_path)
    with h5py.File(tmp_path / "trajectory.h5", "a") as data:
        data["data"].attrs["bddl_file_name"] = binding["bddl_file_name"]
    source["source_task_binding"]["native_bddl_sha256"] = "different-native-task"
    with pytest.raises(ValueError, match="task metadata differs"):
        module.inspect_source(source, tmp_path)


def test_publication_keeps_source_split_even_with_legacy_output_alias(installed, execution_capacity):
    from fastapi import HTTPException
    from local_platform.data_assets.dataset import atomic_json, read_episode, source_fingerprint, write_episode
    from local_platform.generation_control.service import GenerationService
    root, _, source = installed
    service = GenerationService(SimpleNamespace(directory=root / "control", compute_lock=execution_capacity), lambda: [])
    base = make_spec(root, source)
    base["recipe"]["id"] = "unit-source"
    base["request"].update(split="TRAIN", target_episodes=1, max_bytes=1024**2)
    base["sha256"] = "frozen-plan"
    arrays = {"obs__qpos": np.arange(6).reshape(3, 2).astype(np.float32),
              "command__environment_action": np.zeros((2, 4), np.float32), "rewards": np.array([0., 1.]),
              "terminated": np.array([False, True]), "truncated": np.array([False, False]),
              "sim_time_ns": np.array([0, 10, 20], np.int64)}
    def stage(job_id, split, values):
        metadata = {"task_id": source["task_id"], "profile": {"command_fields": {"environment_action": {"units": "normalized_requested"}}},
                    "provenance": {"source_sha256": source["sha256"], "source_episode": "traj_0"},
                    "quality": {"accepted": True, "native_success": True}, "split": split}
        directory = service._job_dir(job_id)
        path = write_episode(directory, "candidate-000000", values, metadata)
        atomic_json(directory / "candidates.json", [{"candidate_id": "candidate-000000", "index": 0, "seed": 12,
                                                    "status": "accepted", "episode_path": path}])
        atomic_json(service._resource("jobs", job_id), {"id": job_id, "lineage_id": job_id, "retry_of": None})
        return read_episode(directory, path)
    metadata, stored = stage("first", "TRAIN", arrays)
    fingerprint = source_fingerprint(metadata, stored)
    atomic_json(service.root / "source-family-aliases.json", {fingerprint: "legacy-import-family"})
    service._publish_job("first", base)
    assert service._families()[module.source_family(base, 0)] == "TRAIN"
    second = copy.deepcopy(base)
    second["request"]["split"] = "DEV"
    changed = dict(arrays, obs__qpos=arrays["obs__qpos"] + 10)
    stage("second", "DEV", changed)
    with pytest.raises(HTTPException) as exc:
        service._publish_job("second", second)
    assert exc.value.status_code == 409
    assert not (service.datasets / "dataset-second").exists()
