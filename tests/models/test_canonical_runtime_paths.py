"""Model identity reads current files directly after legacy links are removed."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_platform.vla import control
from local_platform.vla.artifacts import expected_installation, file_sha256


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("key", sorted(control.MODELS))
def test_model_identity_hashes_canonical_contract_and_spec_files(monkeypatch, key):
    # The interpreter probe is independent of filesystem identity; avoid loading
    # any native ML environment while verifying the actual files being hashed.
    monkeypatch.setattr(control.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout=json.dumps({"python": "/test/python", "python_version": "test",
                           "versions": {"numpy": "test", "grpcio": "test", "protobuf": "test"}})))
    seen = []

    def record_hash(path):
        seen.append(path.relative_to(ROOT))
        return file_sha256(path)

    monkeypatch.setattr(control, "file_sha256", record_hash)
    identity = control.runtime_identity(key)
    assert len(identity["code_sha256"]) == 64
    assert Path("contracts/policy_v2.proto") in seen
    assert Path("local_platform/runtime_paths.py") in seen
    assert any(path.parts[:2] == ("config", "runtime-specs") for path in seen)
    assert all(path.parts[0] not in {"runtime-specs", "embodied_platform_v0_6_1"} for path in seen)
    # All model-specific release manifests must be available without a legacy
    # runtime-specs directory; this does not read model weights or use the GPU.
    assert expected_installation(key)["files"]
