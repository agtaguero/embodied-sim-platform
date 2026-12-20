"""HTTP range safety tests, independent of model or CUDA dependencies."""
import importlib.util
import io
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def downloader(monkeypatch):
    # These tests cover transport assembly; real downloads independently verify
    # native CRC32C and SHA-256 before installation.json is published.
    monkeypatch.setitem(sys.modules, "google_crc32c", SimpleNamespace())
    path = Path(__file__).resolve().parents[2] / "config/runtime-specs/policy-pi05/download_checkpoint.py"
    spec = importlib.util.spec_from_file_location("pi05_download_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(module, "inspect", lambda path, item:
        {"path": item["relative_path"]} if path.is_file() and path.read_bytes() == b"abc" else None)
    return module


def item():
    return {"relative_path": "params/data", "bucket": "test-bucket", "name": "checkpoint/data", "size": 3, "generation": "123"}


class Response(io.BytesIO):
    status = 206
    def __init__(self, value, content_range):
        super().__init__(value)
        self.headers = {"Content-Range": content_range}


def test_resume_uses_exact_range_and_atomic_final_name(downloader, monkeypatch, tmp_path):
    partial = tmp_path / "params/data.part"
    partial.parent.mkdir()
    partial.write_bytes(b"a")
    def get(request, timeout):
        assert request.get_header("Range") == "bytes=1-2"
        assert request.full_url.endswith("?generation=123")
        assert not partial.with_suffix("").exists()
        return Response(b"bc", "bytes 1-2/3")
    monkeypatch.setattr(downloader.urllib.request, "urlopen", get)
    downloader.fetch(tmp_path, item())
    assert (tmp_path / "params/data").read_bytes() == b"abc"
    assert not partial.exists()


def test_wrong_content_range_never_publishes_artifact(downloader, monkeypatch, tmp_path):
    monkeypatch.setattr(downloader.urllib.request, "urlopen", lambda *a, **kw: Response(b"abc", "bytes 0-2/4"))
    with pytest.raises(ValueError, match="byte range"):
        downloader.fetch(tmp_path, item())
    assert not (tmp_path / "params/data").exists()


def test_short_response_retries_from_saved_prefix(downloader, monkeypatch, tmp_path):
    calls = []
    def get(request, timeout):
        calls.append(request.get_header("Range"))
        return Response(b"ab", "bytes 0-2/3") if len(calls) == 1 else Response(b"c", "bytes 2-2/3")
    monkeypatch.setattr(downloader.urllib.request, "urlopen", get)
    downloader.fetch(tmp_path, item())
    assert calls == ["bytes=0-2", "bytes=2-2"]
    assert (tmp_path / "params/data").read_bytes() == b"abc"
