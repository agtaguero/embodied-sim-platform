"""An explicit refresh observes changed dependencies within the same time bucket."""
import json
from types import SimpleNamespace

import pytest

from local_platform import runtimes


@pytest.mark.parametrize("probe", ["python", "benchmark", "gpu"])
def test_explicit_invalidation_rechecks_each_cached_probe_without_waiting(probe, tmp_path, monkeypatch):
    interpreter = tmp_path / "python"
    interpreter.touch()
    state = {"revision": "before", "calls": 0}

    def run(argv, **kwargs):
        state["calls"] += 1
        if argv[0] == "/test/nvidia-smi":
            output = f"Test GPU, 1024, {state['revision']}\n"
        elif "runner.runtime_status" in argv[2]:
            output = json.dumps({"reason": state["revision"]})
        else:
            output = json.dumps({"python": str(interpreter), "available": True,
                                 "packages": {"test-package": state["revision"]}})
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    monkeypatch.setattr(runtimes.subprocess, "run", run)
    monkeypatch.setattr(runtimes.shutil, "which", lambda _: "/test/nvidia-smi")
    readers = {
        "python": lambda: runtimes._probe_python(str(interpreter), 123)["packages"]["test-package"],
        "benchmark": lambda: runtimes._benchmark_status("robotwin", str(interpreter), "test-source", 123)["reason"],
        "gpu": lambda: runtimes._gpu(123)["devices"][0]["driver_version"],
    }
    read = readers[probe]
    runtimes.invalidate_probe_cache()
    try:
        assert read() == "before"
        state["revision"] = "after"
        assert read() == "before"  # The same time bucket normally stays cached.
        assert state["calls"] == 1
        runtimes.invalidate_probe_cache()
        assert state["calls"] == 1  # Invalidation itself starts no process.
        assert read() == "after"
        assert state["calls"] == 2
    finally:
        runtimes.invalidate_probe_cache()
