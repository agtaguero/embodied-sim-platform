import ast
import json
import os
from pathlib import Path
import sys
from threading import Event
import time
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution import worker
from local_platform.cluster_execution.artifacts import INPUT_SCHEMA, PAYLOAD_SCHEMA, digest
from local_platform.cluster_pod.handlers import CLI_MODULES, HANDLERS, NATIVE_SERVICES, run_handler


def envelope():
    return {"schema": "sim-platform-job.v1", "scope": "test", "run_id": "run", "attempt_id": "attempt",
            "fencing_token": 1, "profile_id": "cpu", "profile_sha256": "a" * 64,
            "image_digest": "image@sha256:" + "a" * 64, "handler": "system.resource_probe",
            "payload": {"schema": PAYLOAD_SCHEMA, "inputs": {"schema": INPUT_SCHEMA, "files": [], "sha256": digest([])},
                        "invocation": {}},
            "requirements": {"cpu_slots": 1, "memory_mib": 128, "gpu_memory_mib": 0, "ephemeral_storage_mib": 4},
            "callback_url": "https://controller.test", "deadline_seconds": 5, "request_sha256": "b" * 64}


@pytest.mark.parametrize("matching_marker", [True, False])
def test_delayed_companion_reclamation_after_stop_rpc_timeout(tmp_path, monkeypatch, matching_marker):
    import socket
    from concurrent.futures import ThreadPoolExecutor

    from local_platform.libero_execution import paired
    from local_platform.native.policy_rpc import receive

    path = tmp_path / "control.sock"
    monkeypatch.setattr(paired, "CONTROL", path)
    spec = {**envelope(), "profile_snapshot": {"budgets": {"startup_seconds": 2, "termination_seconds": .4}}}
    with socket.socket(socket.AF_UNIX) as listener, ThreadPoolExecutor(1) as pool:
        listener.bind(str(path))
        listener.listen(1)
        client = paired.SimulatorClient(spec, "test-pod", stop=Event())

        def reclaim():
            with listener.accept()[0] as peer:
                peer.settimeout(2)
                assert receive(peer)["method"] == "stop"
                assert peer.recv(1) == b""  # The RPC has exhausted its own timeout.
            time.sleep(.04)
            path.with_suffix(".reclaimed").write_text(client.channel if matching_marker else "older-attempt")

        future = pool.submit(reclaim)
        if matching_marker:
            client.finish()
            assert client.stopped
        else:
            with pytest.raises(RuntimeError, match="reclamation is unconfirmed"):
                client.finish()
        future.result(timeout=3)


class Controller:
    def __init__(self, *, reject_start=False, cancel=False):
        self.calls, self.reject_start, self.cancel = [], reject_start, cancel

    def call(self, operation, **body):
        self.calls.append((operation, body))
        if operation == "start" and self.reject_start:
            raise RuntimeError("fenced")
        return {"accepted": True, "cancelled": self.cancel}


def setup_worker(tmp_path, monkeypatch, **options):
    inputs = tmp_path / "inputs"; inputs.mkdir()
    real = os.statvfs
    monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(f_flag=real(path).f_flag | os.ST_RDONLY))
    options.setdefault("handler_runner", run_handler)
    return dict(handler_names=HANDLERS, token="test-worker-token-long", pod_uid="pod-a", input_root=inputs,
                output_root=tmp_path / "outputs", runtime_root=tmp_path,
                bootstrap_probe=lambda *_: {"gpu_devices": [], "cpu_slots": 1}, reaper=lambda: None, **options)


def test_worker_start_precedes_execution_and_reap_precedes_publication(tmp_path, monkeypatch):
    control = Controller(); events = []
    def handler(name, invocation, context):
        assert control.calls[0][0] == "start"
        events.append("execute")
        (context.output / "proof").write_text("done")
        return {"status": "succeeded", "cleanup_complete": True}
    args = setup_worker(tmp_path, monkeypatch, control=control, handler_runner=handler)
    args["reaper"] = lambda: events.append("reap")
    result = worker.run(envelope(), **args)
    assert events == ["execute", "reap"]
    assert control.calls[-1][0] == "result"
    manifest = json.loads((Path(result["output_directory"]) / result["artifacts"]["path"]).read_bytes())
    assert manifest["pod_uid"] == "pod-a"
    assert result["status"] == "succeeded"


def test_rejected_start_never_runs_handler(tmp_path, monkeypatch):
    args = setup_worker(tmp_path, monkeypatch, control=Controller(reject_start=True),
        handler_runner=lambda *_: pytest.fail("fenced worker executed"))
    with pytest.raises(RuntimeError, match="fenced"):
        worker.run(envelope(), **args)


def test_large_result_is_immutable_artifact_not_control_transaction(tmp_path, monkeypatch):
    monkeypatch.setenv("SIM_PLATFORM_WORKER_TOKEN", "must-not-reach-native-children")
    control = Controller()
    def handler(name, invocation, context):
        assert os.environ["SIM_PLATFORM_MEMORY_MIB"] == "128"
        assert "SIM_PLATFORM_WORKER_TOKEN" not in os.environ
        return {"status": "succeeded", "cleanup_complete": True, "large": "x" * 1024**2}
    result = worker.run(envelope(), **setup_worker(tmp_path, monkeypatch, control=control, handler_runner=handler))
    assert len(json.dumps(control.calls[-1][1]).encode()) < 16384
    assert result["result_file"]["size_bytes"] > 1024**2
    assert json.loads((Path(result["output_directory"]) / "attempt-result.json").read_bytes())["large"] == "x" * 1024**2
    assert os.environ["SIM_PLATFORM_WORKER_TOKEN"] == "must-not-reach-native-children"


def test_failed_reclamation_cannot_publish(tmp_path, monkeypatch):
    control = Controller()
    args = setup_worker(tmp_path, monkeypatch, control=control,
        handler_runner=lambda *_: {"status": "succeeded", "cleanup_complete": True})
    def failed_reap():
        raise RuntimeError("unreaped")
    args["reaper"] = failed_reap
    with pytest.raises(RuntimeError, match="unreaped"):
        worker.run(envelope(), **args)
    assert not any(name == "result" for name, _ in control.calls)


def test_heartbeat_cancellation_reaches_handler_and_cleanup(tmp_path, monkeypatch):
    control = Controller()
    def handler(name, invocation, context):
        control.cancel = True
        until = time.monotonic() + 2
        while time.monotonic() < until:
            context.check()
            time.sleep(.01)
        pytest.fail("cancellation did not reach handler")
    args = setup_worker(tmp_path, monkeypatch, control=control, handler_runner=handler, heartbeat_seconds=.01)
    result = worker.run(envelope(), **args)
    assert result["status"] == "cancelled"
    assert result["cleanup_complete"] is True


def test_heartbeat_cancellation_during_input_verification_prevents_dispatch(tmp_path, monkeypatch):
    control, stop = Controller(), Event()
    localize = worker.localize_inputs

    def verify(*args):
        inputs = localize(*args)
        control.cancel = True
        assert stop.wait(2)
        return inputs

    monkeypatch.setattr(worker, "localize_inputs", verify)
    args = setup_worker(tmp_path, monkeypatch, control=control, stop=stop, heartbeat_seconds=.01,
                        handler_runner=lambda *_: pytest.fail("cancelled worker dispatched a handler"))
    result = worker.run(envelope(), **args)
    assert result["status"] == "cancelled" and result["cleanup_complete"]
    assert control.calls[-1][0] == "result"


@pytest.mark.parametrize("cancelled", [True, False])
def test_stopped_qualification_does_not_launch_a_supervisor(tmp_path, cancelled):
    from local_platform.cluster_execution.qualification_capture import capture

    context = worker.Context(envelope(), "pod-a", tmp_path, tmp_path, {}, "test", Controller(), Event(),
                             time.monotonic() + 10)
    if cancelled:
        context.stop.set()
    deadline = context.deadline if cancelled else time.monotonic() - 1
    with pytest.raises(InterruptedError if cancelled else TimeoutError):
        capture(context, [sys.executable, "-c", "pass"], tmp_path, "SIM_PLATFORM_CAPTURE_PARENT_PID", deadline)
    assert not (tmp_path / "capture-cleanup.json").exists()


def test_bootstrap_checks_actual_cgroup_and_cuda_uuid(tmp_path, monkeypatch):
    from local_platform.native import cpu_resources
    from local_platform.execution_capacity import gpu
    monkeypatch.setattr(cpu_resources, "available_slots", lambda: 2)
    monkeypatch.setattr(cpu_resources, "quota_limits", lambda: [2])
    monkeypatch.setattr(worker, "_memory_limits", lambda: [128 * worker.MIB])
    monkeypatch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_bavail=1024 * worker.MIB, f_frsize=1))
    monkeypatch.setattr(gpu, "discover", lambda: [{"uuid": "GPU-aaaa", "memory_total_mib": 100, "memory_free_mib": 80}])
    monkeypatch.setattr(gpu, "_cuda_visible_uuids", lambda: {"GPU-aaaa"})
    requirements = {"cpu_slots": 2, "memory_mib": 128, "gpu_memory_mib": 64, "ephemeral_storage_mib": 100}
    assert worker.bootstrap(requirements, tmp_path)["cuda_visible_uuids"] == ["GPU-aaaa"]
    monkeypatch.setattr(gpu, "_cuda_visible_uuids", lambda: {"GPU-bbbb"})
    with pytest.raises(RuntimeError, match="exactly"):
        worker.bootstrap(requirements, tmp_path)
    monkeypatch.setattr(cpu_resources, "quota_limits", lambda: [])
    with pytest.raises(RuntimeError, match="finite"):
        worker.bootstrap(requirements, tmp_path)


def test_registry_entries_exist_and_arbitrary_module_is_rejected():
    root = Path(__file__).resolve().parents[2]
    for module in CLI_MODULES.values():
        parsed = ast.parse((root / (module.replace(".", "/") + ".py")).read_text())
        assert any(isinstance(item, ast.If) and "__main__" in ast.unparse(item.test) for item in parsed.body), module
    for module, name in NATIVE_SERVICES.values():
        parsed = ast.parse((root / (module.replace(".", "/") + ".py")).read_text())
        assert any(isinstance(item, ast.ClassDef) and item.name == name for item in parsed.body)
    with pytest.raises(ValueError, match="Unknown trusted"):
        run_handler("os.system", {"arguments": ["anything"]}, None)


@pytest.mark.parametrize("gpu,configured,expected", [
    (False, {}, {}),
    (True, {}, {"VK_ICD_FILENAMES": "/etc/vulkan/icd.d/nvidia_icd.json"}),
    (True, {"VK_DRIVER_FILES": "/driver/custom.json"}, {"VK_DRIVER_FILES": "/driver/custom.json"}),
    (True, {"VK_ICD_FILENAMES": "/driver/custom.json"}, {"VK_ICD_FILENAMES": "/driver/custom.json"}),
])
def test_gpu_child_uses_installed_cdi_vulkan_manifest(monkeypatch, gpu, configured, expected):
    from local_platform.cluster_execution.pod import child_environment

    manifest = Path("/etc/vulkan/icd.d/nvidia_icd.json")
    monkeypatch.setattr(Path, "is_file", lambda path: path == manifest)
    environment = dict(configured)
    if gpu:
        environment["SIM_PLATFORM_ASSIGNED_GPU"] = "GPU-allocated"
    child = child_environment(environment)
    assert {name: child[name] for name in ("VK_DRIVER_FILES", "VK_ICD_FILENAMES") if name in child} == expected


def test_resource_probe_runs_bounded_work_and_does_not_claim_qualification(tmp_path, monkeypatch):
    control = Controller()
    args = setup_worker(tmp_path, monkeypatch, control=control)
    result = worker.run(envelope(), **args)
    assert result["status"] == "succeeded"
    root = Path(result["output_directory"])
    value = json.loads((root / result["result_file"]["path"]).read_bytes())
    assert value["probe"]["hash_iterations"] > 0
    assert value["probe"]["native_qualification"] is False
    manifest = json.loads((root / result["artifacts"]["path"]).read_bytes())
    assert any(row["path"] == "resource-probe.json" for row in manifest["files"])


@pytest.mark.parametrize("outside", [False, True])
def test_native_inspection_confines_assets_to_its_localized_input(tmp_path, monkeypatch, outside):
    pytest.importorskip("mujoco")
    from local_platform.cluster_execution.artifacts import file_identity
    from local_platform.native.worker_identity import worker_code_identity

    args = setup_worker(tmp_path, monkeypatch, control=Controller())
    args["runtime_root"] = Path(worker.__file__).resolve().parents[2]
    asset = args["input_root"] / "ball.xml"
    asset.write_text('<mujoco><worldbody><body><freejoint/><geom type="sphere" size=".1"/></body></worldbody></mujoco>')
    entries = [{"path": asset.name, **file_identity(asset)}]
    spec = envelope()
    spec.update(handler="cli.resource_inspection", deadline_seconds=40)
    spec["payload"].update(inputs={"schema": INPUT_SCHEMA, "files": entries, "sha256": digest(entries)},
        invocation={"request": {"entrypoint": {"$output": "request.json"} if outside else {"$input": asset.name},
            "steps": 10, "implementation_sha256": worker_code_identity("local_platform.asset_inspection.worker")},
            "result_path": {"$output": "result.json"}})
    result = worker.run(spec, **args)
    inspection = json.loads((Path(result["output_directory"]) / "result.json").read_bytes())
    if outside:
        assert result["status"] == "failed"
        assert "inside the worker staging directory" in inspection["engine_load"]["diagnosis"]
    else:
        assert result["status"] == "succeeded", inspection["engine_load"]
        assert inspection["engine_load"]["status"] == inspection["physics"]["status"] == "passed"
        assert inspection["physics"]["completed_steps"] == 10
        assert inspection["geometry"]["complete"]


@pytest.mark.parametrize("changed", [False, True])
def test_v2_worker_checks_the_bound_data_before_invoking_handler(tmp_path, monkeypatch, changed):
    from local_platform.cluster_execution.artifacts import BUNDLE_SCHEMA, MANIFEST_FILE, canonical, file_identity

    def handler(name, invocation, context):
        assert not changed
        assert Path(invocation["source"]).read_bytes() == b"frozen data"
        return {"status": "succeeded", "cleanup_complete": True}

    args = setup_worker(tmp_path, monkeypatch, control=Controller(), handler_runner=handler)
    bundle = args["input_root"] / "bundles" / "example"
    files = bundle / "files"
    files.mkdir(parents=True)
    source = files / "sample"
    source.write_bytes(b"frozen data")
    entries = [{"path": "sample", **file_identity(source)}]
    manifest = bundle / MANIFEST_FILE
    manifest.write_bytes(canonical({"schema": INPUT_SCHEMA, "files": entries, "sha256": digest(entries)}))
    value = envelope()
    value["payload"] = {"schema": BUNDLE_SCHEMA, "inputs": {"path": MANIFEST_FILE, **file_identity(manifest)},
                        "input_subdirectory": "bundles/example", "invocation": {"source": {"$input": "sample"}}}
    if changed:
        source.write_bytes(b"other bytes")
    result = worker.run(value, **args)
    assert result["status"] == ("failed" if changed else "succeeded")
    if changed:
        assert "Input content differs" in json.loads((Path(result["output_directory"]) / "attempt-result.json").read_bytes())["error"]
def test_internal_grant_retries_only_a_confirmed_missing_observation(monkeypatch):
    import io
    from urllib.error import HTTPError
    from local_platform.cluster_execution import worker

    monkeypatch.setenv("SIM_PLATFORM_BOOTSTRAP_WAIT_SECONDS", "5")
    grant = worker.ControlClient(
        {"callback_url":"https://api.example/internal/v1","attempt_id":"attempt-probe","fencing_token":1},
        "fixture-bearer-credential", "pod-1")
    calls = []

    def not_verified(request, **kwargs):
        calls.append(request.full_url)
        if len(calls) == 1:
            raise HTTPError(request.full_url, 425, "Too early", {}, io.BytesIO(b'{"detail":"POD_NOT_VERIFIED"}'))
        return io.BytesIO(b'{"accepted":true,"worker_lease":{"state":"ACTIVE","remaining_seconds":60}}')

    monkeypatch.setattr(worker, "urlopen", not_verified)
    monkeypatch.setattr(worker.time, "sleep", lambda _: None)
    assert grant.call("start", evidence={})["accepted"]
    assert calls == ["https://api.example/internal/v1/attempts/attempt-probe/grant"] * 2

    def denied(request, **kwargs):
        calls.append(request.full_url)
        raise HTTPError(request.full_url, 403, "Fenced", {}, io.BytesIO(b'{"detail":"ATTEMPT_FENCED"}'))

    monkeypatch.setattr(worker, "urlopen", denied)
    with pytest.raises(HTTPError) as failure:
        grant.call("start", evidence={})
    assert failure.value.code == 403 and len(calls) == 3


def test_internal_heartbeat_uses_only_acknowledged_monotonic_time(monkeypatch):
    import io
    from urllib.error import URLError
    from local_platform.cluster_execution import worker

    clock = [10.0]
    monkeypatch.setattr(worker.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(worker.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setenv("SIM_PLATFORM_BOOTSTRAP_WAIT_SECONDS", "5")
    client = worker.ControlClient(
        {"callback_url": "https://api.example/internal/v1", "attempt_id": "attempt-test", "fencing_token": 2},
        "fixture-worker-credential",
        "pod-2",
    )
    calls = []
    replies = ["ok", "timeout", "ok"]

    def transport(request, *, timeout, **kwargs):
        calls.append((request.full_url, request.data, timeout))
        action = replies.pop(0) if replies else "timeout"
        if action == "timeout":
            raise URLError(TimeoutError("link interrupted"))
        return io.BytesIO(b'{"accepted":true,"worker_lease":{"state":"ACTIVE","remaining_seconds":2.0}}')

    monkeypatch.setattr(worker, "urlopen", transport)
    client.call("start", evidence={})
    clock[0] += 0.25
    client.call("heartbeat", evidence={"processed": 10})
    assert calls[1][1] == calls[2][1] and client.remaining() == pytest.approx(1.8)
    end = client.lease_end
    with pytest.raises(TimeoutError, match="acknowledged|Acknowledged"):
        client.call("heartbeat", evidence={"processed": 11})
    assert clock[0] >= end and client.remaining() == 0
    count = len(calls)
    with pytest.raises(TimeoutError):
        client.call("result", result={"status": "succeeded"})
    assert len(calls) == count
