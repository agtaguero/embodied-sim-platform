"""Route environment inspection and smoke runs to the same trusted benchmark image."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from local_platform import runtimes
from local_platform.benchmark_resources.service import BenchmarkResources
from local_platform.cluster_execution import runner
from local_platform.cluster_execution.configuration import ClusterProfile, GPUClass
from local_platform.cluster_execution.environment_routes import environment_profile
from local_platform.cluster_execution.protocol import AttemptProtocol
from local_platform.cluster_execution.service import ClusterService
from local_platform.execution_capacity.resources import Resources
from local_platform.runs.manager import Manager
from local_platform.runs.models import RunCreate


def profile(key, pin):
    gpu = GPUClass("test", "test", 8192, {"nvidia.com/gpu.product": "test",
                   "execution.sim-platform.io/gpu-sharing": "exclusive"})
    return ClusterProfile(key, f"test/{key}@sha256:" + pin * 64,
                          ("runtime.probe", "service.evaluation_preflight", "service.evaluation"),
                          Resources(2, 4096, 4096, 4096), gpu_class=gpu)


def service(**targets):
    config = SimpleNamespace(routes={"generic_run." + key: value.id for key, value in targets.items()},
                             profiles={value.id: value for value in targets.values()})
    return ClusterService(AttemptProtocol(None, config))


def setup_manager(tmp_path):
    cluster = service(maniskill=profile("sapien", "a"), libero=profile("mujoco", "b"))
    cluster.executor.configuration.controller_input_root = str(tmp_path / "inputs")
    cluster.executor.configuration.controller_output_root = str(tmp_path / "outputs")
    return Manager(tmp_path, cluster_execution=cluster)


def result():
    catalog = runtimes.display_catalog({})
    system = runtimes.display_system({})
    for item in catalog:
        item["backends"][0].update(available=True, reason="")
    for row in system["runtimes"]:
        row.update(available=True, reason="")
    return {"catalog": catalog, "system": system}


def test_configuration_rejects_unknown_scope_missing_handler_and_cpu():
    target = profile("env", "a")
    with pytest.raises(ValueError, match="Unknown environment"):
        service(unknown=target)
    for handler in target.handlers:
        with pytest.raises(ValueError, match="same profile"):
            service(libero=replace(target, handlers=tuple(h for h in target.handlers if h != handler)))
    with pytest.raises(ValueError, match="standalone GPU"):
        service(libero=replace(target, resources=Resources(2, 4096, 0, 2048), gpu_class=None))


@pytest.mark.parametrize("benchmark, layout", [
    ("libero", "libero-native/libero-vla-default.v1"),
    ("libero", "libero-suite/libero-suite-goal-stove"),
    ("robocasa", "robocasa-native/pretrain-v4"),
    ("robocasa", "robocasa-mimicgen/OpenFridgeDrawer"),
    ("robotwin", "robotwin-native/serial-easy-v4-bundle"),
    ("simpler", "simpler-native/visual-matching-v1"),
])
def test_environment_rejects_another_benchmarks_registered_source(benchmark, layout):
    binding = {"ref": "artifact://default/7919afa8-7045-4d4c-b22a-5a14b4d23bed@3",
               "sha256": "c" * 64, "file_count": 3, "expanded_bytes": 128 * 1024**2, "layout": layout}
    target = replace(profile("env", "a"), source_artifact=binding)
    cluster = service(**{benchmark: target})
    assert environment_profile(cluster, benchmark)[1] == target
    with pytest.raises(ValueError, match="registered source"):
        service(maniskill=target)


def test_one_eligible_profile_and_legacy_mapping_cannot_capture_an_unconfigured_benchmark(tmp_path):
    target = profile("env", "a")
    cluster = service(maniskill=target)
    cluster.executor.configuration.routes["generic_run"] = target.id
    assert cluster.profile_for("service.evaluation", route="generic_run.libero") == target
    manager = Manager(tmp_path, cluster_execution=cluster)
    with pytest.raises(HTTPException, match="generic_run.libero") as info:
        manager.prepare(RunCreate(benchmark_id="libero", task_id="alpha", backend_id="mujoco"))
    assert info.value.status_code == 503
    assert environment_profile(cluster, "maniskill") == ("generic_run.maniskill", target)
    resources = BenchmarkResources(manager)
    assert resources.checks_supported("maniskill")
    assert not resources.checks_supported("libero")
    assert not resources.checks_supported("robodojo")


def test_refresh_merges_only_target_rows_and_keeps_last_probe_visible(tmp_path):
    manager = setup_manager(tmp_path)
    published = result()
    seen = []

    def observe(scope, handler, invocation, **kwargs):
        seen.append((kwargs["route"], kwargs["start"], kwargs["refresh"]))
        assert (scope, handler, invocation) == ("runtime_inspection", "runtime.probe", {"config": {}})
        if kwargs["route"] == "generic_run.libero":
            return {"task_id": "running", "refreshing": True}, None
        return {"checked_at": "2026-12-22T00:00:00Z", "task_id": "done"}, published

    manager.cluster_execution.display_probes = SimpleNamespace(observe=observe)
    catalog, system = manager.inspect_display(refresh=True)
    statuses = {item["id"]: item["runtime_inspection"] for item in catalog}
    assert statuses["maniskill"]["state"] == "checked"
    assert statuses["libero"]["refreshing"] and statuses["libero"]["task_id"] == "running"
    assert "未配置" in statuses["robocasa"]["error"]
    assert {x["id"] for x in catalog if x["backends"][0]["available"]} == {"maniskill"}
    assert {x["id"] for x in system["runtimes"] if x["available"]} == {"maniskill"}
    assert system["runtime_inspection"]["refreshing"] and not system["runtime_inspection"]["checked_at"]
    assert system["mode"] == "kubernetes" and system["hardware_scope"] == "controller"
    assert seen == [("generic_run.maniskill", True, True), ("generic_run.libero", True, True)]
    assert manager.cached is None
    statuses["maniskill"]["checked_at"] = "edited"
    next_rows, _ = manager.inspect_display()
    assert all("runtime_inspection" not in row for row in published["catalog"])
    assert next(i for i in next_rows if i["id"] == "maniskill")["runtime_inspection"]["checked_at"] != "edited"
    assert seen[-2:] == [("generic_run.maniskill", False, False), ("generic_run.libero", False, False)]


@pytest.mark.parametrize("invalid", ["missing", "duplicate", "manifest", "backend", "error"])
def test_wrong_image_results_cannot_mark_a_benchmark_ready(tmp_path, invalid):
    manager = setup_manager(tmp_path)
    observation = result()
    bad = next(item for item in observation["catalog"] if item["id"] == "maniskill")
    if invalid == "missing":
        observation["catalog"].remove(bad)
    elif invalid == "duplicate":
        observation["system"]["runtimes"].append({"id": "maniskill"})
    elif invalid == "manifest":
        bad["manifest_sha256"] = "f" * 64
    elif invalid == "backend":
        bad["backends"][0]["runtime_id"] = "libero"

    def observe(*args, route, **kwargs):
        if invalid == "error" and route == "generic_run.maniskill":
            raise ValueError("probe unavailable")
        return {"checked_at": "2026-12-22T00:00:00Z"}, observation

    manager.cluster_execution.display_probes = SimpleNamespace(observe=observe)
    catalog, system = manager.inspect_display(refresh=True)
    entries = {item["id"]: item for item in catalog}
    assert not entries["maniskill"]["backends"][0]["available"]
    assert not entries["maniskill"]["runtime_inspection"]["checked_at"]
    assert entries["libero"]["backends"][0]["available"]
    assert system["runtime_inspection"]["error"].startswith("maniskill")


def test_pvc_cold_read_never_launches_a_worker_and_strict_probe_is_per_image(tmp_path, monkeypatch):
    manager = setup_manager(tmp_path)
    seen, cleared = [], []

    def run(self, scope, key, handler, invocation, *, route, cancelled):
        seen.append(route)
        assert handler == "runtime.probe" and not cancelled()
        handle = SimpleNamespace(cleanup_inputs=lambda: cleared.append(route))
        return nullcontext(SimpleNamespace(result=result(), handle=handle))

    # Keep the real class for modules first imported during this test.
    monkeypatch.setattr(runner.RemoteWorkerRunner, "run", run)
    assert manager.inspect_display()[1]["runtime_inspection"]["state"] == "unchecked"
    assert not seen
    catalog, system = manager.inspect_display(refresh=True)
    assert system["runtime_inspection"]["state"] == "checked"
    assert {x["id"] for x in catalog if x["backends"][0]["available"]} == {"maniskill", "libero"}
    assert manager.inspect_display()[0] == catalog
    assert seen == cleared == ["generic_run.maniskill", "generic_run.libero"]


def test_preflight_and_dispatch_bind_the_same_route_image_and_profile(tmp_path, monkeypatch):
    manager = setup_manager(tmp_path)
    cluster = manager.cluster_execution
    calls = []
    target = cluster.executor.configuration.profiles["sapien"]
    spec = RunCreate(benchmark_id="maniskill", backend_id="sapien", task_id="PickCube-v1")
    receipt = {"state": "succeeded", "cleanup_complete": True, "result_sha256": "a" * 64}
    cluster.executor.store = SimpleNamespace(get=lambda key: receipt, list=lambda: [])

    def preflight(self, scope, task, handler, invocation, **kwargs):
        calls.append((handler, kwargs["route"], kwargs["profile"]))
        verified = runner.VerifiedRemoteResult(directory=None, manifest={}, result={"binding": {}, "cluster": {
            "profile_sha256": target.sha256, "image_digest": target.image}},
            handle=SimpleNamespace(cleanup_inputs=lambda: None),
            attempt={"attempt_id": "check", "result_sha256": receipt["result_sha256"]})
        return verified

    class Submitted(Exception):
        pass

    def begin(self, scope, task, handler, invocation, **kwargs):
        calls.append((handler, kwargs["route"], kwargs["profile"]))
        raise Submitted

    monkeypatch.setattr(runner.RemoteWorkerRunner, "run", preflight)
    monkeypatch.setattr(runner.RemoteWorkerRunner, "begin", begin)
    binding = manager.prepare(spec)
    run = {**spec.model_dump(), "status": "queued", "execution_binding": binding}
    monkeypatch.setattr(manager.store, "get", lambda *args, **kw: run)
    with pytest.raises(Submitted):
        manager._execute_cluster("case")
    assert calls == [("service.evaluation_preflight", "generic_run.maniskill", target),
                     ("service.evaluation", "generic_run.maniskill", target)]
    cluster.executor.configuration.profiles["sapien"] = profile("sapien", "d")
    with pytest.raises(RuntimeError, match="重新冻结"):
        manager._execute_cluster("case")
    cluster.executor.configuration.profiles["sapien"] = target
    run["execution_binding"]["cluster"].pop("environment_route")
    with pytest.raises(RuntimeError, match="重新冻结"):
        manager._execute_cluster("case")
    assert len(calls) == 2
