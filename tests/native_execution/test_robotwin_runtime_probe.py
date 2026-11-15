"""CPU-only identity probe boundaries with tiny explicit synthetic inputs."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from local_platform.robotwin_execution import native, probe
from local_platform.runners import robotwin


def test_importing_probe_or_worker_does_not_import_simulator_or_gpu_libraries():
    script = "import sys; import local_platform.robotwin_execution.probe; import local_platform.robotwin_serial.worker; print(','.join(sorted(set(sys.modules) & {'torch','jax','sapien','warp','envs','curobo'})))"
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=10)
    assert result.stdout.strip() == ""


@pytest.mark.parametrize("mutate", [False, True])
def test_batch_reuses_hashes_and_rejects_changed_snapshot(tmp_path, monkeypatch, mutate):
    monkeypatch.setattr(probe, "AssetBatch", lambda: SimpleNamespace(get=lambda *a: None, check=lambda: None))
    path = tmp_path / "native-source.py"
    path.write_text("synthetic-source")
    original_sha = native._sha
    reads = []

    def counted_sha(file):
        reads.append(file)
        return original_sha(file)

    calls = 0

    def inspect(source, task, difficulty):
        nonlocal calls
        calls += 1
        result = {"task_id": task, "difficulty": difficulty, "sha256": native._sha(path)}
        if mutate and calls == 1:
            path.write_text("changed-synthetic-source")
        return None, None, result, None

    monkeypatch.setattr(native, "_sha", counted_sha)
    monkeypatch.setattr(native, "inspect_runtime", inspect)
    monkeypatch.setattr(robotwin, "source_identity", lambda path: {"source_path": str(tmp_path)})
    monkeypatch.setattr(native.importlib.metadata, "distributions", lambda: [])
    configurations = [{"task_id": "synthetic-task", "difficulty": value} for value in ("easy", "hard")]
    if mutate:
        with pytest.raises(ValueError, match="changed"):
            probe.batch_identity(tmp_path, configurations)
    else:
        result = probe.batch_identity(tmp_path, configurations)
        assert len(result["items"]) == 2
        assert result["items"][0]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert reads == [path]


def test_batch_input_and_single_output_are_bounded(monkeypatch):
    with pytest.raises(ValueError, match="1..1000"):
        probe.batch_identity("/absent", [])
    monkeypatch.setattr(native, "inspect_runtime", lambda *args: (None, None, {"large": "x" * probe.MAX_IDENTITY_BYTES}, None))
    with pytest.raises(ValueError, match="exceeds"):
        probe.runtime_identity("/absent", "synthetic-task", "easy")
