"""Synthetic Pod handoff only. No simulator, official reader or site qualification."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi import HTTPException
import pytest

from local_platform.cluster_execution import artifacts
from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.pod import validate_cluster_identity
from local_platform.cluster_execution.worker import _sealed_completion
from local_platform.cluster_pod.handlers import run_handler
from local_platform.data_assets import dataset_inspection
from local_platform.data_assets.dataset import atomic_json, read_json, write_episode
from local_platform.execution_capacity.resources import Resources
from local_platform.generation import catalog, export_identity, export_worker, exports, lerobot_export, worker
from local_platform.generation.native_validation import service_evidence
from local_platform.native.content import digest, file_digest
from local_platform.native.source_identity import with_execution_dependencies
from tests.control_plane.test_cluster_remote_runner import remote  # noqa: F401
from tests.data_assets.test_dataset_assets_bridge import services  # noqa: F401
from tests.generation.test_generation_dataset import episode
from tests.generation.test_generation_export_identity import export_checkout  # noqa: F401
from tests.generation.test_generation_panda_assets import package  # noqa: F401


def synthetic_generation(invocation, context):
    spec_flag, source, output_flag, destination = invocation["arguments"]
    assert (spec_flag, output_flag) == ("--spec", "--output-dir")
    spec = read_json(Path(source))
    validate_cluster_identity(spec["cluster"], context)
    worker.verify_runtime(spec)
    worker.verify_provider(spec)
    arrays, metadata = episode()
    metadata["profile"].update(robot_id="panda", control_mode="pd_joint_pos")
    arrays["sim_time_ns"][:] = [0, 50_000_000, 100_000_000]
    path = write_episode(Path(destination), "candidate-000000", arrays, metadata)
    candidate = dict(candidate_id="candidate-000000", index=0, seed=spec["request"]["seed"],
                     status="accepted", episode_path=path)
    atomic_json(Path(destination) / "provider-result.json", {"candidates": [candidate]})
    return {"status": "succeeded"}


@pytest.fixture
def simulated_reader(monkeypatch):
    """Only emulate the external library and interpreter. Keep the real frame comparisons and ZIP."""
    class Dataset:
        @classmethod
        def create(cls, name, *, root, fps, **kwargs):
            cls.rows, cls.fps, cls.binding = [], fps, (name, root)
            return cls(name, root=root)

        def __init__(self, name, *, root, **kwargs):
            assert (name, root) == self.binding
            self.num_episodes = 1
            self.meta = SimpleNamespace(info={"codebase_version": "v3.0"})
            self.hf_dataset = SimpleNamespace(with_format=lambda _: self.rows)

        def add_frame(self, row):
            self.rows.append(row)

        def save_episode(self):
            assert len(self.rows) == 2

        def finalize(self):
            pass

        def __len__(self):
            return len(self.rows)

        def __getitem__(self, index):
            row = dict(self.rows[index])
            for key, value in row.items():
                if key != "task":
                    if value.ndim == 3:
                        value = value.transpose(2, 0, 1) / 255
                    row[key] = SimpleNamespace(numpy=lambda value=value: value)
            return dict(row, episode_index=0, frame_index=index, timestamp=index / self.fps)

    def run(command, **kwargs):
        assert command[1:4] == ["-B", "-m", "local_platform.generation.lerobot_export"]
        assert command[6] == "--code-sha256"
        with monkeypatch.context() as patch:
            patch.setitem(sys.modules, "torch", SimpleNamespace(set_num_threads=lambda _: None))
            patch.setattr(lerobot_export, "official_reader", lambda: (Dataset, "v3.0"))
            lerobot_export.write_and_verify(command[4], command[5], expected_code_sha256=command[7])
        return subprocess.CompletedProcess(command, 0)

    process = SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL, STDOUT=subprocess.STDOUT)
    monkeypatch.setattr(exports, "subprocess", process)
    return Dataset


@pytest.fixture
def exporter(export_checkout):  # noqa: F811
    """The controller and simulated CPU worker hash independent source trees."""
    for name in with_execution_dependencies(export_worker.ROOT, ["local_platform/generation/export_worker.py"]):
        path = export_checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(export_worker.ROOT / name, path)
    return export_checkout


@pytest.fixture
def handoff(services, remote, package, exporter, simulated_reader, monkeypatch):  # noqa: F811
    generation, _, _ = services
    runner, store = remote
    config = runner.configuration
    recipe = dict(id="synthetic-panda", benchmark_id="unit", task_id="unit-task", method="SCRIPT_PLANNER",
                  provider="maniskill_motionplanning", robot_id="panda", control_mode="pd_joint_pos", release="test")
    monkeypatch.setattr(catalog, "recipe_definitions", lambda: [(recipe, "maniskill")])
    monkeypatch.setattr(catalog, "_runtime", lambda *_: dict(available=True, python=sys.executable,
                        maniskill_package_asset_root=str(package / "assets"), versions={}))

    def profile(name, *handlers):
        return ClusterProfile(name, name + "@sha256:" + digest(name), handlers, Resources(1, 512, 0, 16))

    data = profile("data", "generation.publish", "dataset.inspect")
    routes = {"generation.maniskill_motionplanning": profile("generator", "generation.freeze", "cli.generation"),
              "dataset_publication": data, "dataset_inspection": data,
              "dataset_export": profile("exporter", "cli.dataset_export")}

    def select(route, handler):
        assert handler in routes[route].handlers
        return routes[route]

    def submit(scope, run_id, *, handler, payload, profile_id):
        selected = next(p for p in routes.values() if p.id == profile_id)
        token = len(store.rows) + 1
        identity = dict(scope=scope, run_id=run_id, attempt_id=f"attempt-{token}", fencing_token=token)
        envelope = dict(identity, handler=handler, payload=payload, profile_id=profile_id,
                        profile_sha256=selected.sha256, image_digest=selected.image,
                        requirements={"ephemeral_storage_mib": selected.resources.ephemeral_storage_mib})
        root = Path(config.controller_output_root) / "attempts" / identity["attempt_id"]
        pod = f"pod-{token}"
        output = artifacts.prepare_output(root, scope, run_id, identity["attempt_id"], pod)
        directory = Path(config.controller_input_root) / payload["input_subdirectory"]
        with monkeypatch.context() as patch:
            patch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))
            inputs = artifacts.localize_inputs(*artifacts.bundle_inputs(payload, directory))
        context = SimpleNamespace(output=output, envelope=envelope, runtime_root=package.parent, check=lambda: None)
        invocation = artifacts.resolve_references(payload["invocation"], inputs, output, context.runtime_root)
        if handler == "cli.generation":
            value = synthetic_generation(invocation, context)
        elif handler in ("dataset.inspect", "cli.dataset_export"):
            if handler == "dataset.inspect":
                result = dataset_inspection.run(invocation["request"], report_invalid=True)
            else:
                with monkeypatch.context() as patch:
                    patch.setenv("SIM_PLATFORM_LEROBOT_PYTHON", sys.executable)
                    patch.setattr(export_worker, "ROOT", exporter)
                    patch.setattr(export_identity, "ROOT", exporter)
                    result = export_worker.export(invocation["request"])
            response = {"ok": True, "result": result}
            atomic_json(Path(invocation["result_path"]), response)
            value = {"status": "succeeded", "value": response}
        else:
            value = run_handler(handler, invocation, context)
        result = _sealed_completion(output, value, envelope, pod, {})
        result["output_directory"] = str(Path(config.output_root) / output.relative_to(root))
        attempt = dict(identity, pod_uid=pod, envelope=envelope, result=result, result_sha256=digest(result),
                       state="succeeded", cleanup_complete=True, cancelled_at=None)
        store.rows.append(attempt)
        return attempt

    runner.executor.submit = submit
    runner.executor.resolve_profile = select
    cluster = SimpleNamespace(executor=runner.executor, profile_for=lambda handler, route: select(route, handler))
    for target in (generation.manager, generation.manager.compute_lock):
        monkeypatch.setattr(target, "cluster_execution", cluster, raising=False)
    plan = generation.create_plan({"recipe_id": recipe["id"], "purpose": "NATIVE_VALIDATION", "max_candidates": 1})
    assert plan["status"] == "READY" and not plan["recipe"]["available"]
    job_id = generation.submit(plan["id"])["id"]
    generation._execute_cluster(job_id)
    job = generation.job(job_id)
    assert job["status"] == "succeeded" and job["data_asset_binding"], job
    assert service_evidence(generation, recipe["id"], plan["recipe"]["identity_sha256"]) is None
    return generation, plan, job, store


def test_separate_workers_register_once_and_reject_corrupted_export(handoff):
    service, plan, job, store = handoff
    recipe = plan["recipe"]
    record = service.finalize_native_validation(job["id"], registration_id="synthetic-registration")
    assert service_evidence(service, recipe["id"], recipe["identity_sha256"]) == record
    assert (record["job_id"], record["job_status"]) == (job["id"], job["status"])
    assert record["plan_sha256"] == plan["sha256"]
    assert record["worker_code_sha256"] == worker.code_identity()
    assert record["export"]["id"] == "export-" + digest("synthetic-registration")[:32]
    assert service.job(job["id"])["native_validation"]["export_id"] == record["export"]["id"]
    archive, metadata = service.training_export(record["export"]["id"])
    assert record["export"]["sha256"] == file_digest(archive)
    assert record["export"]["metadata_sha256"] == digest(metadata)
    with ZipFile(archive) as bundle:
        assert bundle.testzip() is None
        manifest = service.dataset(job["dataset_id"])
        assert json.loads(bundle.read("provenance/native/manifest.json")) == manifest
        report = json.loads(bundle.read("provenance/export.json"))
        assert report["dataset_sha256"] == record["dataset_sha256"] == manifest["sha256"]
        assert report["frames"] == 2 and report["episodes"] == 1
        assert report["export_code_sha256"] == plan["execution"]["lerobot_export_code_sha256"]
        assert report["export_code_sha256"] == export_identity.code_identity()
    assert service.finalize_native_validation(job["id"], registration_id="synthetic-registration") == record
    assert [a["scope"] for a in store.rows] == [
        "generation_freeze", "generation", "dataset_publication", "dataset_inspection", "dataset_export"]
    request = store.rows[-1]["envelope"]["payload"]["invocation"]["request"]
    inspection = store.rows[-2]["envelope"]["payload"]["invocation"]["request"]
    assert inspection["implementation_sha256"] == dataset_inspection.code_identity()
    assert inspection["manifest_sha256"] == record["dataset_sha256"]
    assert request["implementation_sha256"] == export_worker.code_identity()
    assert request["lerobot_code_sha256"] == report["export_code_sha256"]
    assert service.create_plan({"recipe_id": recipe["id"]})["status"] == "READY"
    with archive.open("r+b") as stream:
        stream.write(b"!")
    assert service.create_plan({"recipe_id": recipe["id"]})["status"] == "BLOCKED"
    with pytest.raises(HTTPException, match="已有验收证据无法读回"):
        service.finalize_native_validation(job["id"])


@pytest.mark.parametrize(("change", "reason"), [
    ("preflight", "云端生成预检证据不可用"),
    ("completion", "原生验收缺少一致的执行完成记录"),
    ("export_worker", "Export implementation differs"),
    ("lerobot_export", "LeRobot 导出代码身份已改变"),
    ("reader_frame_count", "官方 LeRobot 读回的 episode/帧数/版本不一致"),
    ("both_writers", "官方 LeRobot 写入读回结果与原生轨迹不一致"),
    ("inspection_during_export", "Dataset inspection receipt changed"),
])
def test_drift_cannot_publish_or_admit(handoff, exporter, simulated_reader, monkeypatch, change, reason):
    service, plan, job, store = handoff
    if change == "preflight":
        store.get(plan["cluster"]["preflight_attempt_id"])["result_sha256"] = "0" * 64
    elif change == "reader_frame_count":
        monkeypatch.setattr(simulated_reader, "__len__", lambda _: 1)
    elif change == "completion":
        path = service._job_dir(job["id"]) / "completion.json"
        completion = read_json(path)
        completion["counts"]["accepted_episodes"] = 0
        atomic_json(path, completion)
    elif change == "inspection_during_export":
        executor = service.manager.cluster_execution.executor
        submit = executor.submit
        inspection, = (row for row in store.rows if row["scope"] == "dataset_inspection")

        def invalidate(*args, **kwargs):
            attempt = submit(*args, **kwargs)
            if attempt["scope"] == "dataset_export":
                inspection["result_sha256"] = "0" * 64
            return attempt

        monkeypatch.setattr(executor, "submit", invalidate)
    else:
        if change == "both_writers":
            # Even when the controller and exporter agree, the generation plan still binds the earlier writer.
            monkeypatch.setattr(export_identity, "ROOT", exporter)
        name = "export_worker" if change == "export_worker" else "lerobot_export"
        with (exporter / f"local_platform/generation/{name}.py").open("a") as source:
            source.write("\n# independent image revision\n")
    with pytest.raises(HTTPException, match=reason):
        service.finalize_native_validation(job["id"])
    assert service.job(job["id"]) == job
    assert not service.records.paths("native-validation-records")
    assert not service.records.paths("native-validations")
    assert service.create_plan({"recipe_id": plan["recipe"]["id"]})["status"] == "BLOCKED"
