"""Image-owned serial services must work without constructing the controller's queue."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from local_platform.cluster_pod.handlers import run_handler
from local_platform.execution_errors import AttemptFenced
from local_platform.models import cluster_qualification
from local_platform.robocasa_serial import service as casa
from local_platform.robotwin_serial import service as twin


@pytest.mark.parametrize("kind,adapter", [("robotwin", twin), ("robocasa", casa)])
def test_serial_preflight_and_execution_use_the_same_qualified_worker(tmp_path, monkeypatch, kind, adapter):
    source = kind + "_serial_native"
    root, output = tmp_path / "image", tmp_path / "attempt"
    output.mkdir()
    encoder = root / ".runtimes/tools/bin/ffmpeg"
    encoder.parent.mkdir(parents=True)
    encoder.write_bytes(b"encoder")
    binding_path = root / "binding.json"
    binding_path.write_bytes(b"{}")
    image = {"image_digest": "sha256:" + "1" * 64, "profile_sha256": "2" * 64}
    context = SimpleNamespace(runtime_root=root, output=output, check=Mock(), cancelled=Mock(return_value=False),
        environment={}, pod_uid="pod", report=Mock(), control=SimpleNamespace(call=Mock(return_value={})),
        envelope=dict(image, profile_id=kind, run_id="run", attempt_id="attempt", fencing_token=1, deadline_seconds=90),
        simulator=SimpleNamespace(rpc=Mock()))
    # Temporary synthetic qualification exercises the actual content and heartbeat checks.
    model_id = "1" * 16
    binding = {"binding_path": str(binding_path), "identity_sha256": "3" * 64,
               "native_source": str(root / "src"), "native_python": str(root / "python")}
    cluster_qualification._publish_proof(kind, {"id": model_id, "status": "READY"}, binding,
                                         [binding_path], None, None, context)
    proof = str(output / "cluster-qualification.json")
    config = {"id": "single", "task_id": "task", "groups": {"difficulty": "easy"}}
    stream = {"eval_seed": 0, "configuration_id": "single", "max_steps": 30, "task_id": "task",
              "difficulty": "easy", "requested_cases": 1, "split": "pretrain",
              "tasks": [{"task_id": "task", "max_steps": 30}]}
    plan = {"protocol": {"id": "example"}, "configurations": [config]}
    if kind == "robotwin":
        report = {"items": [{"task_id": "task", "difficulty": "easy"}]}
    else:
        report = {"0": {"schema": "robocasa-official-sequence-runtime.v2", "split": "pretrain",
                         "gym_kwargs": {"split": "pretrain", "seed": 0},
                         "tasks": [{"task_id": "task", "horizon": 30}]}}
    probe = Mock(return_value=SimpleNamespace(stdout=json.dumps(report)))
    execute = Mock(return_value={"status": "completed", "cleanup_complete": True})
    monkeypatch.setattr(adapter, "subprocess", SimpleNamespace(run=probe))
    monkeypatch.setattr(adapter, "driver_identity", lambda: {})
    monkeypatch.setattr(adapter, "implementation_sources", lambda: [])
    monkeypatch.setattr(adapter, "get_protocol", lambda _: {"sha256": "4" * 64})
    monkeypatch.setattr(adapter, "execute", execute)
    inputs = {"model_id": model_id}
    pre = run_handler("service.native_preflight", {"source": source, "plan": plan, "streams": [stream],
                      "inputs": inputs, "qualification_file": proof}, context)
    assert pre["status"] == "succeeded" and pre["cluster"]["native_qualification"] is False
    assert probe.call_args.args[0][0] == binding["native_python"]
    assert probe.call_args.kwargs["cwd"] == root
    value = {"plan": plan, "streams": [stream], "preflight": pre["preflight"]}
    run = {"id": "run", "_" + kind + "_serial_budget": {"wall_seconds": 60}}
    document = tmp_path / "request.json"
    document.write_text(json.dumps({"schema": "cluster-native-invocation.v1", "source": source,
        "cluster": dict(pre["cluster"], preflight_request=inputs), "run": run, "value": value, "stream": stream}))
    request = {"document": str(document), "qualification_file": proof}
    with pytest.raises(ValueError, match="qualification"):
        run_handler("service.native", {"document": str(document)}, context)
    other = "robotwin" if kind == "robocasa" else "robocasa"
    wrong = tmp_path / "different-service.json"
    wrong.write_text(json.dumps({"kind": other}))
    with pytest.raises(ValueError, match="different native service"):
        run_handler("service.native", dict(request, qualification_file=str(wrong)), context)
    binding_path.write_bytes(b"changed")
    with pytest.raises(AttemptFenced, match="bytes changed"):
        run_handler("service.native", request, context)
    binding_path.write_bytes(b"{}")
    encoder.write_bytes(b"replacement")
    with pytest.raises(ValueError, match="differs from its target-image preflight"):
        run_handler("service.native", request, context)
    context.simulator.rpc.call.assert_not_called()
    execute.assert_not_called()
    encoder.write_bytes(b"encoder")
    assert run_handler("service.native", request, context)["status"] == "succeeded"
    assert probe.call_count == 3
    context.simulator.rpc.call.assert_called_once_with("start")
    execute.assert_called_once()
    spec = execute.call_args.args[0]
    assert spec["model_identity"] == binding["identity_sha256"] and spec["paired_policy"] is True
    assert execute.call_args.kwargs["ownership"]["pod_uid"] == context.pod_uid
    assert json.loads((output / "execution-preflight.json").read_bytes())["preflight"] == pre["preflight"]
