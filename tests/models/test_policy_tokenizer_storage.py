"""Installed policy inputs must survive deletion of optional download caches."""
import hashlib
import importlib.util
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def runtime(monkeypatch):
    path = Path(__file__).resolve().parents[2] / "config/runtime-specs/policy-robodojo-pi05/runtime.py"
    spec = importlib.util.spec_from_file_location("tokenizer_storage_runtime", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    payload = b"test tokenizer bytes"
    monkeypatch.setattr(module, "SPEC", {"tokenizer": {
        "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(), "url": "https://invalid.test/tokenizer"}})
    monkeypatch.setattr(module.urllib.request, "urlopen", lambda *_: pytest.fail("Must reuse verified local bytes"))
    return module, payload


@pytest.mark.parametrize("source", [".models/pi05-libero/tokenizer", ".cache/robodojo-pi05/openpi/big_vision"])
def test_install_then_read_without_cache(tmp_path, runtime, monkeypatch, source):
    module, payload = runtime
    original = tmp_path / source / "paligemma_tokenizer.model"
    original.parent.mkdir(parents=True)
    original.write_bytes(payload)
    target = module.tokenizer(tmp_path, install=True)
    assert target.is_relative_to(tmp_path / ".models/robodojo-pi05-tokenizer")
    if (tmp_path / ".cache").exists():
        shutil.rmtree(tmp_path / ".cache")
    assert module.tokenizer(tmp_path, install=False).read_bytes() == payload
    monkeypatch.setattr(module.sys, "path", list(module.sys.path))
    with monkeypatch.context() as env:
        for name in ("OPENPI_DATA_HOME", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE", "WANDB_MODE"):
            env.setenv(name, "test-previous-value")
        module.setup_paths(tmp_path, tmp_path / "source")
        assert Path(module.os.environ["OPENPI_DATA_HOME"]) == target.parent.parent
    assert not (tmp_path / ".cache").exists()
    target.write_bytes(b"x" * len(payload))
    with pytest.raises(RuntimeError, match="mismatched tokenizer"):
        module.tokenizer(tmp_path, install=False)


def test_execution_does_not_install_or_fall_back_to_cache(tmp_path, runtime):
    module, payload = runtime
    original = tmp_path / ".cache/robodojo-pi05/openpi/big_vision/paligemma_tokenizer.model"
    original.parent.mkdir(parents=True)
    original.write_bytes(payload)
    with pytest.raises(FileNotFoundError, match="install first"):
        module.tokenizer(tmp_path, install=False)
    assert not (tmp_path / ".models").exists()


def test_openpi_resolves_verified_tokenizer_without_changing_cache_permissions(tmp_path, runtime, monkeypatch):
    module, payload = runtime
    target = tmp_path / ".models/robodojo-pi05-tokenizer/openpi/big_vision/paligemma_tokenizer.model"
    target.parent.mkdir(parents=True)
    target.write_bytes(payload)
    before = target.stat()
    download = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "openpi.shared", SimpleNamespace(download=download))
    module.bind_local_inputs(tmp_path)
    assert download.maybe_download("gs://big_vision/paligemma_tokenizer.model", gs={"token": "anon"}) == target
    assert download.maybe_download(tmp_path) == tmp_path
    assert target.stat().st_ctime_ns == before.st_ctime_ns
    with pytest.raises(ValueError, match="Unregistered remote"):
        download.maybe_download("gs://other/tokenizer.model")


def test_installed_tokenizer_cannot_point_back_into_cache(tmp_path, runtime):
    module, _ = runtime
    cache = tmp_path / ".cache"
    cache.mkdir()
    models = tmp_path / ".models"
    models.mkdir()
    (models / "robodojo-pi05-tokenizer").symlink_to(cache, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        module.tokenizer(tmp_path, install=True)
    assert list(cache.iterdir()) == []
