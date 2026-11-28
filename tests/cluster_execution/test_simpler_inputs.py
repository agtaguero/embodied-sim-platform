from hashlib import sha256
from pathlib import Path

import pytest

from local_platform.cluster_execution.artifact_store import native_package, simpler_inputs


def test_rebuilt_simpler_checkout_preserves_the_pinned_texture_mode(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    for mount in simpler_inputs.MOUNTS.values():
        (root / mount).mkdir(parents=True)
    (name,) = simpler_inputs.EXECUTABLE_ASSETS
    area, texture = name.split("/", 1)
    source = root / simpler_inputs.MOUNTS[area] / texture
    source.parent.mkdir(parents=True)
    source.write_bytes(b"pinned fixture")
    source.chmod(0o755)
    monkeypatch.setattr(simpler_inputs, "INDEX_SHA256", sha256(simpler_inputs.index_bytes(root)).hexdigest())
    registration = simpler_inputs.registration(Path(__file__).resolve().parents[2])
    archive, staged = tmp_path / "assets.zip", tmp_path / "staged"
    pin = native_package.prepare(root, simpler_inputs.LAYOUT, archive, registration)
    native_package.unpack(archive, staged, pin, lambda: None, registration)
    assert (staged / name).read_bytes() == source.read_bytes()
    assert (staged / name).stat().st_mode & 0o100
    (staged / name).chmod(0o644)
    with pytest.raises(ValueError, match="asset mode"):
        native_package.unpack(archive, staged, pin, lambda: None, registration)
