import hashlib
import json
from pathlib import Path
import sys

import pytest

from local_platform.generation import worker


def test_worker_rechecks_installed_native_source_without_importing_simulator(tmp_path, monkeypatch):
    path = tmp_path / "mani_skill" / "native.py"
    path.parent.mkdir()
    path.write_text("version = 1\n")
    class Distribution:
        files = [Path("mani_skill/native.py"), Path("other.py")]
        @staticmethod
        def locate_file(entry):
            return tmp_path / entry
    monkeypatch.setattr(worker.importlib.metadata, "distribution", lambda name: Distribution())
    hashes = {"mani_skill/native.py": hashlib.sha256(path.read_bytes()).hexdigest()}
    source_hash = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    spec = {"execution": {"python": sys.executable, "versions": {}, "native_source_sha256": source_hash},
            "worker_code_sha256": worker.code_identity()}
    worker.verify_runtime(spec)
    assert "mani_skill" not in sys.modules
    path.write_text("version = 2\n")
    with pytest.raises(ValueError, match="Installed ManiSkill source"):
        worker.verify_runtime(spec)
