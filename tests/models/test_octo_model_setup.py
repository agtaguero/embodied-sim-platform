import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from scripts.setup import setup_octo_models as setup


def component(data=b"fixed public checkpoint", *, lfs=True):
    record = {"path": "100/default/checkpoint", "size_bytes": len(data)}
    record.update({"sha256": hashlib.sha256(data).hexdigest()} if lfs else
                  {"git_blob_sha1": hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()})
    return {"id": "octo-small", "repository": "rail-berkeley/octo-small", "revision": "a" * 40, "files": [record]}


@pytest.fixture
def download_errors(monkeypatch):
    # The control-plane test environment intentionally has no Hub/requests.
    # Model setup runs with the download environment's real transport packages.
    class ChunkedEncodingError(Exception):
        pass
    class HTTPError(Exception):
        pass
    errors = SimpleNamespace(ChunkedEncodingError=ChunkedEncodingError, HTTPError=HTTPError)
    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(exceptions=errors))
    monkeypatch.setitem(sys.modules, "requests.exceptions", errors)
    return errors


def test_only_explicit_cache_miss_enables_network(monkeypatch, download_errors):
    class Miss(Exception):
        pass
    calls = []
    def fetch(**kwargs):
        calls.append(kwargs)
        if kwargs["local_files_only"]:
            raise Miss()
        return "local-result"
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=fetch))
    monkeypatch.setitem(sys.modules, "huggingface_hub.utils", SimpleNamespace(LocalEntryNotFoundError=Miss))
    assert setup.cached_download(revision="fixed") == "local-result"
    assert [row["local_files_only"] for row in calls] == [True, False]
    def other_failure(**kwargs):
        raise OSError("unrelated local corruption")
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=other_failure))
    with pytest.raises(OSError, match="corruption"):
        setup.cached_download(revision="fixed")


def test_interrupted_response_resumes_same_fixed_download(monkeypatch, download_errors):
    class Miss(Exception):
        pass
    calls, waits = [], []
    def fetch(**kwargs):
        calls.append(kwargs)
        if kwargs["local_files_only"]:
            raise Miss()
        if len(calls) < 4:
            raise download_errors.ChunkedEncodingError("incomplete response")
        return "retained-partial-now-complete"
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=fetch))
    monkeypatch.setitem(sys.modules, "huggingface_hub.utils", SimpleNamespace(LocalEntryNotFoundError=Miss))
    monkeypatch.setattr(setup.time, "sleep", waits.append)
    args = {"revision": "fixed", "filename": "checkpoint", "local_dir": "same-root", "token": False}
    assert setup.cached_download(**args) == "retained-partial-now-complete"
    assert calls == [{**args, "local_files_only": True}, *[{**args, "local_files_only": False}] * 3]
    assert waits == [1, 2]


@pytest.mark.parametrize("failure,network_calls", [("incomplete", 5), ("http", 1)])
def test_download_retry_is_bounded_and_does_not_mask_other_failures(monkeypatch, failure, network_calls, download_errors):
    class Miss(Exception):
        pass
    error = download_errors.ChunkedEncodingError("incomplete") if failure == "incomplete" else download_errors.HTTPError("forbidden")
    calls = []
    def fetch(**kwargs):
        if kwargs["local_files_only"]:
            raise Miss()
        calls.append(kwargs)
        raise error
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=fetch))
    monkeypatch.setitem(sys.modules, "huggingface_hub.utils", SimpleNamespace(LocalEntryNotFoundError=Miss))
    monkeypatch.setattr(setup.time, "sleep", lambda seconds: None)
    with pytest.raises(type(error)) as caught:
        setup.cached_download(revision="fixed")
    assert caught.value is error
    assert len(calls) == network_calls


@pytest.mark.parametrize("lfs", [True, False])
def test_pinned_download_is_verified_and_reused_without_network(tmp_path, monkeypatch, lfs):
    calls = []
    def download(**kwargs):
        calls.append(kwargs)
        path = Path(kwargs["local_dir"]) / kwargs["filename"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixed public checkpoint")
        return str(path)
    monkeypatch.setattr(setup, "cached_download", download)
    spec = component(lfs=lfs)
    result = setup.acquire(tmp_path, spec)
    assert result["validation_status"] == "INSTALLATION_ONLY"
    assert calls[0]["revision"] == spec["revision"] and calls[0]["token"] is False
    assert setup.acquire(tmp_path, spec) == result and len(calls) == 1
    path = Path(calls[0]["local_dir"]) / calls[0]["filename"]
    path.write_bytes(b"x" * path.stat().st_size)
    with pytest.raises(ValueError, match="digest mismatch"):
        setup.acquire(tmp_path, spec)
    assert len(calls) == 1, "An existing corrupt artifact must not be silently overwritten"


def test_download_cannot_escape_through_a_symlink(tmp_path):
    root = tmp_path / ".models/octo"
    root.mkdir(parents=True)
    external = tmp_path / "unrelated"
    external.mkdir()
    (root / "octo-small").symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        setup.acquire(tmp_path, component())
    assert list(external.iterdir()) == []


def test_reviewed_inventory_includes_only_tokenizer_inputs_not_t5_weights():
    source = json.loads((setup.ROOT / "config/runtime-specs/policy-octo/source.json").read_text())
    assert {row["path"] for row in source["tokenizer"]["files"]} == {"config.json", "tokenizer.json", "spiece.model"}
    assert source["tokenizer"]["encode_with_model"] is False
    assert source["validation_status"] == "NOT_VERIFIED"


def test_tokenizer_alias_is_private_verified_and_does_not_replace_existing_revision(tmp_path):
    spec = component(lfs=False)
    spec.update(id="t5-base", repository="google-t5/t5-base")
    spec["files"][0]["path"] = "tokenizer.json"
    source = tmp_path / ".models/octo/t5-base" / spec["revision"]
    source.mkdir(parents=True)
    (source / "tokenizer.json").write_bytes(b"fixed public checkpoint")
    cache = setup.prepare_tokenizer_runtime(tmp_path, spec)
    assert cache == tmp_path / ".models/octo/tokenizer-runtime"
    assert not (tmp_path / ".cache").exists()
    # Use a subprocess: configure_offline_tokenizer intentionally sets HF env.
    import subprocess
    subprocess.run([sys.executable, "-c",
                    "from pathlib import Path; from local_platform.vla.octo import configure_offline_tokenizer; "
                    "import sys; configure_offline_tokenizer(Path(sys.argv[1]), sys.argv[2])",
                    str(cache), spec["revision"]], check=True)
    assert setup.prepare_tokenizer_runtime(tmp_path, spec) == cache
    reference = cache / "models--t5-base/refs/main"
    reference.write_text("b" * 40)
    with pytest.raises(ValueError, match="existing tokenizer cache revision"):
        setup.prepare_tokenizer_runtime(tmp_path, spec)
    assert reference.read_text() == "b" * 40
    reference.write_text(spec["revision"])
    target = cache / "models--t5-base/snapshots" / spec["revision"] / "tokenizer.json"
    target.write_bytes(b"x" * target.stat().st_size)
    with pytest.raises(ValueError, match="digest mismatch"):
        setup.prepare_tokenizer_runtime(tmp_path, spec)


def test_policy_package_does_not_import_simulator_initializer(tmp_path, monkeypatch):
    import importlib
    from local_platform.vla import octo
    root = tmp_path / "simpler_env"
    root.mkdir()
    (root / "__init__.py").write_text("raise RuntimeError('simulator must stay in its own process')")
    (root / "native_leaf.py").write_text("VALUE = 42")
    monkeypatch.setattr(octo, "verify_source", lambda *args: None)
    monkeypatch.delitem(sys.modules, "simpler_env", raising=False)
    try:
        octo.expose_policy_source(tmp_path, "a" * 40)
        leaf = importlib.import_module("simpler_env.native_leaf")
        assert leaf.VALUE == 42
        assert Path(leaf.__file__) == root / "native_leaf.py"
        with pytest.raises(RuntimeError, match="fresh interpreter"):
            octo.expose_policy_source(tmp_path, "a" * 40)
    finally:
        sys.modules.pop("simpler_env.native_leaf", None)
        sys.modules.pop("simpler_env", None)
