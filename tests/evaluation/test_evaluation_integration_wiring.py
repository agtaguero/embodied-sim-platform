"""Exercise the service-to-worker policy handoff without loading any weights."""
from local_platform.runs import manager as run_manager
from local_platform.runs import models as run_models

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


from local_platform.integration import make_evaluation_protocol, resolve_binding
from local_platform.native.serde import digest
from local_platform.vla import control


ROOT = Path(__file__).resolve().parents[2]


def policy_handoff(tmp_path, monkeypatch, benchmark, *, ready_version="2.0.0", ready_sha=None, ready_input=None):
    """Use real policy_config and policy_session; replace only the process."""
    manager = run_manager.Manager(tmp_path / "data")
    model = {"id": "registered-model", "algorithm": "pi05-libero", "status": "READY",
             "model_kind": "vision_language_action", "manifest_sha256": "a" * 64,
             "weights_sha256": "b" * 64}
    manager.models._save("models", model)
    task = {"id": "synthetic-dispatch-task", "benchmark_id": benchmark,
            "suite": "libero_spatial" if benchmark == "libero" else "test-suite",
            "supported_robots": ["panda"], "default_robot": "panda"}
    plan = resolve_binding(model, task)
    protocol = make_evaluation_protocol(model, task, {"episodes": 1, "max_steps": 1}, binding=plan)
    runtime = {"python": sys.executable, "code_sha256": "c" * 64}
    policy = {"model_id": model["id"], "model_manifest_sha256": model["manifest_sha256"],
              "weights_sha256": model["weights_sha256"], "runtime": runtime,
              "protocol": protocol, "protocol_sha256": digest(protocol), "integration_plan": plan}
    spec = dict(run_models.RunCreate(benchmark_id=benchmark, task_id=task["id"],
        backend_id=protocol["backend_id"], policy_id="registered_model", model_id=model["id"],
        purpose="model_evaluation", episodes=1, max_steps=1, capture_mode="none").model_dump())
    binding = {"python": sys.executable, "versions": {}, "policy": policy}
    run, _ = manager.store.create(spec, {}, None, binding)
    process = SimpleNamespace(pid=123456, poll=lambda: None)
    terminated = []

    def launch(argv, **kwargs):
        config_path = Path(argv[argv.index("--config") + 1])
        assert config_path.stat().st_mode & 0o777 == 0o600, "policy config holds the bearer token"
        private = json.loads(config_path.read_text())
        assert private["integration_plan"] == plan
        assert private["binding"]["policy_runtime_release_id"] == "local-vla-policy.v3"
        ready = {"manifest_sha256": model["manifest_sha256"], "endpoint": "127.0.0.1:50000",
                 "protocol_version": ready_version,
                 "input_profile_id": ready_input or plan["input_profile"], "output_profile_id": plan["output_profile"],
                 "integration_plan_sha256": ready_sha if ready_sha is not None else plan["sha256"],
                 "validation": {"source": "test fixture; no model execution"}}
        Path(argv[argv.index("--ready-file") + 1]).write_text(json.dumps(ready))
        kwargs['started'](process)
        return process

    # Substitute only this service's supervisor creation; the separate worker
    # below still exercises the actual dispatch process.
    try:
        with monkeypatch.context() as patch:
            patch.setattr(control, "runtime_identity", lambda key: runtime)
            patch.setattr(run_manager, "SupervisedProcess", launch)
            patch.setattr(manager, "terminate", terminated.append)
            with manager.policy_session(run["id"]) as client_path:
                assert client_path.stat().st_mode & 0o777 == 0o600, "client config holds the bearer token"
                client = json.loads(client_path.read_text())
                assert client["integration_plan"] == plan
                assert client["model_identity"]["integration_plan"] == plan
                assert client["binding"]["policy_runtime_release_id"] == "local-vla-policy.v3"
                assert not {"weights_path", "manifest_path", "vla_key"}.intersection(client)
        assert terminated == [process]
        assert manager.policy_processes == {}
        return spec, client_path, client
    finally:
        manager.store.db.close()
        manager.models.db.close()


@pytest.mark.parametrize("benchmark", ["libero"])
def test_frozen_plan_reaches_worker_v2_dispatch(tmp_path, monkeypatch, benchmark):
    spec, client_path, client = policy_handoff(tmp_path, monkeypatch, benchmark)
    spec["source_path"] = str(tmp_path / "configured native source")
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec))
    output = tmp_path / "worker-output"
    # Isolate worker.main's Linux parent-death signal from the pytest process.
    # Native simulators/RPC are replaced at the dispatch seam; no inference or
    # simulator success is asserted by this wiring-only regression.
    program = '''
import json
import sys
import types
from pathlib import Path
from local_platform import worker

spec_path, output_path, client_path = sys.argv[1:]
expected = json.loads(Path(client_path).read_text())

def integrated(spec, emit, record, config, media, *, output_dir, source_path):
    assert config == expected
    assert config["integration_plan"] == config["model_identity"]["integration_plan"]
    assert spec["benchmark"] == config["integration_plan"]["benchmark_id"]
    assert source_path == spec["source_path"]
    return ([{"episode": 1, "seed": spec["seed"], "reward": 0.0, "steps": 1,
              "success": False, "terminated": False, "truncated": True}],
            [], {}, {"dispatch": "integration-v2", "integration_plan_sha256": config["integration_plan"]["sha256"],
                     "source_path": source_path})

def legacy(*args, **kwargs):
    raise AssertionError("Frozen v2 plan reached legacy model runner")

for name, run in (("runner", integrated), ("libero", legacy)):
    module = types.ModuleType("local_platform.model_evaluation." + name)
    module.run = run
    sys.modules[module.__name__] = module

sys.argv = ["worker", "--spec", spec_path, "--output-dir", output_path,
            "--policy-config", client_path]
raise SystemExit(worker.main())
'''
    process = subprocess.run([sys.executable, "-c", program, str(spec_path), str(output), str(client_path)],
                             cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert process.returncode == 0, process.stdout + process.stderr
    result = json.loads((output / "result.json").read_text())
    assert result["validation_kind"] == "model_evaluation"
    assert result["provenance"]["dispatch"] == "integration-v2"
    assert result["provenance"]["integration_plan_sha256"] == client["integration_plan"]["sha256"]
    assert result["provenance"]["source_path"] == spec["source_path"]


@pytest.mark.parametrize("identity", [{"ready_version": "1.0.0"}, {"ready_sha": "0" * 64}, {"ready_input": "libero-model-input-v1"}])
def test_v2_handoff_rejects_wrong_runtime_protocol_or_binding(tmp_path, monkeypatch, identity):
    with pytest.raises(RuntimeError, match="适配协议或冻结计划不一致"):
        policy_handoff(tmp_path, monkeypatch, "libero", **identity)
    assert not list(tmp_path.rglob("policy-client-private.json"))
