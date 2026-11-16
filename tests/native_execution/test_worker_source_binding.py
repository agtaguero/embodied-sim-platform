"""Frozen source locations must reach both LIBERO worker dispatch paths."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("purpose", ["environment_smoke_test", "model_evaluation"])
@pytest.mark.parametrize("configured_source", [False, True])
def test_libero_dispatch_preserves_frozen_source(tmp_path, purpose, configured_source):
    # Keep worker.main's Linux parent-death signal outside the pytest process.
    source = str(tmp_path / "custom LIBERO checkout") if configured_source else None
    spec = dict(benchmark_id="libero", task_id="synthetic-worker-dispatch-task",
                backend_id="mujoco", policy_id="registered_model" if purpose == "model_evaluation" else "zero",
                purpose=purpose, episodes=1, max_steps=1, seed=42)
    if source:
        spec["source_path"] = source
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec))
    policy_path = tmp_path / "policy.json"
    policy_path.write_text("{}")
    output = tmp_path / "output"
    program = '''
import json
import sys
import types
from pathlib import Path
from local_platform import worker

spec_path, output_path, policy_path = sys.argv[1:]
spec = json.loads(Path(spec_path).read_text())
expected_source = spec.get("source_path")

def run(received_spec, emit, record, *args, media=None, output_dir, source_path=None):
    assert source_path == expected_source, (source_path, expected_source)
    assert received_spec.get("source_path") == source_path
    return ([{"episode": 1, "seed": 42, "reward": 0.0, "steps": 1,
              "success": False, "terminated": False, "truncated": True}],
            [], {"libero": "fixture"}, {"source_path": source_path})

module = "model_evaluation.libero" if spec["purpose"] == "model_evaluation" else "runners.libero"
runner = types.ModuleType("local_platform." + module)
runner.run = run
sys.modules[runner.__name__] = runner
sys.argv = ["worker", "--spec", spec_path, "--output-dir", output_path,
            "--policy-config", policy_path]
raise SystemExit(worker.main())
'''
    process = subprocess.run([sys.executable, "-c", program, str(spec_path), str(output), str(policy_path)],
                             cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert process.returncode == 0, process.stdout + process.stderr
    result = json.loads((output / "result.json").read_text())
    assert result["validation_kind"] == purpose
    assert result["provenance"]["source_path"] == source
