"""CPU-only security, integrity and resume checks; never contact the Hub/aria2."""
import fcntl
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest


SOURCE = Path(__file__).resolve().parents[2] / "config/runtime-specs/policy-groot17/prepare_assets.py"
spec = importlib.util.spec_from_file_location("groot_asset_download", SOURCE)
assets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assets)
REVISION = "a" * 40
SECRET = "hf_this_token_must_never_reach_aria2"
SIGNED_URL = "https://cas-bridge.xethub.hf.co/object?X-Amz-Signature=private-signed-value"
CONTENT = b"real-test-tensor-content"


def test_existing_release_needs_matching_inventory_and_real_bytes(tmp_path, monkeypatch):
    from local_platform.vla import artifacts
    entry = {"path": "tensor", "sha256": hashlib.sha256(CONTENT).hexdigest(), "size_bytes": len(CONTENT)}
    release = {"repository": "test", "revision": REVISION, "source_revision": REVISION}
    monkeypatch.setattr(artifacts, "expected_installation", lambda key: {**release, "files": {"tensor"}})
    monkeypatch.setattr(assets, "RELEASE_FILES_SHA256", artifacts.digest([entry]))
    assert not assets.verify_existing(tmp_path)
    (tmp_path / "tensor").write_bytes(CONTENT)
    manifest = {**release, "algorithm": "groot17-libero10", "files": [entry]}
    (tmp_path / "installation.json").write_text(json.dumps(manifest))
    assert assets.verify_existing(tmp_path)
    (tmp_path / "tensor").write_bytes(b"x" * len(CONTENT))
    with pytest.raises(ValueError, match="content changed"):
        assets.verify_existing(tmp_path)
    entry["sha256"] = hashlib.sha256((tmp_path / "tensor").read_bytes()).hexdigest()
    (tmp_path / "installation.json").write_text(json.dumps(manifest))
    assert not assets.verify_existing(tmp_path)


@pytest.fixture
def setup(tmp_path):
    entry = SimpleNamespace(rfilename="model.safetensors", size=len(CONTENT),
                            lfs=SimpleNamespace(sha256=hashlib.sha256(CONTENT).hexdigest()))
    snapshot = (tmp_path / ".models/groot17-libero10/libero_10/dependencies/huggingface"
                / "models--nvidia--Cosmos-Reason2-2B/snapshots" / REVISION)
    stage = tmp_path / ".cache/downloads/groot17-cosmos" / REVISION
    return SimpleNamespace(project=tmp_path, snapshot=snapshot, stage=stage, entry=entry,
                           final=snapshot / entry.rfilename, partial=stage / entry.rfilename,
                           sidecar=stage / (entry.rfilename + ".aria2"),
                           hub=snapshot / ".cache/huggingface/download")


def download(case, **kwargs):
    assets.download_cosmos_tensor(case.project, case.snapshot, assets.COSMOS_REPOSITORY,
                                  REVISION, case.entry, **kwargs)


def fake_aria(monkeypatch, case, *, content=CONTENT, code=0):
    calls = []
    monkeypatch.setattr(assets, "authorized_cosmos_url", lambda *_: SIGNED_URL)
    class Input(io.BytesIO):
        def close(self):
            self.delivered = self.getvalue()
            super().close()
    class Process:
        returncode = code
        def __init__(self, command, **kwargs):
            calls.append({"command": command, **kwargs, "initial_partial": case.partial.read_bytes() if case.partial.exists() else None,
                          "initial_sidecar": case.sidecar.read_bytes() if case.sidecar.exists() else None})
            self.stdin = Input()
            calls[-1]["pipe"] = self.stdin
            case.partial.write_bytes(content)
            case.sidecar.write_bytes(b"binary-resume-bitmap-without-URLs")
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def poll(self):
            return self.returncode
    monkeypatch.setattr(assets.subprocess, "Popen", Process)
    return calls


def test_signed_url_only_reaches_stdin_and_success_is_verified(monkeypatch, setup, capsys):
    monkeypatch.setenv("HF_TOKEN", SECRET)
    monkeypatch.setenv("HUGGING_FACE_HUB_TOKEN", SECRET)
    monkeypatch.setenv("UNRELATED_SECRET", SECRET)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    calls = fake_aria(monkeypatch, setup)
    download(setup, connections=16)
    call = calls[0]
    assert call["pipe"].delivered == (SIGNED_URL + "\n").encode()
    assert call["stdout"] == call["stderr"] == subprocess.DEVNULL
    assert call["stdin"] == subprocess.PIPE
    assert call["env"]["PATH"] == "/usr/bin:/bin"
    command = " ".join(call["command"])
    assert SIGNED_URL not in command and SECRET not in command
    assert SECRET not in repr(call["env"])
    for option in ("--no-conf=true", "--no-netrc=true", "--enable-rpc=false", "--input-file=-", "--log=/dev/null",
                   "--max-connection-per-server=16", "--split=16"):
        assert option in call["command"]
    assert not any("save-session" in option or "header=" in option for option in call["command"])
    output = capsys.readouterr()
    assert SIGNED_URL not in output.out + output.err and SECRET not in output.out + output.err
    assert setup.final.read_bytes() == CONTENT and not setup.partial.exists() and not setup.sidecar.exists()
    for path in setup.project.rglob("*"):
        if path.is_file():
            assert SIGNED_URL.encode() not in path.read_bytes() and SECRET.encode() not in path.read_bytes()


@pytest.mark.parametrize("content", [b"short", b"x" * len(CONTENT)])
def test_size_or_digest_failure_never_publishes_and_preserves_resume(monkeypatch, setup, content):
    fake_aria(monkeypatch, setup, content=content)
    with pytest.raises(ValueError, match="size/SHA256"):
        download(setup)
    assert not setup.final.exists()
    assert setup.partial.read_bytes() == content and setup.sidecar.exists()


def test_failed_transfer_keeps_aria2_partial_and_bitmap(monkeypatch, setup):
    calls = fake_aria(monkeypatch, setup, content=CONTENT[:5], code=22)
    with pytest.raises(RuntimeError, match="exit code 22"):
        download(setup)
    assert not setup.final.exists() and setup.partial.read_bytes() == CONTENT[:5]
    calls = fake_aria(monkeypatch, setup)
    download(setup)
    assert calls[0]["initial_partial"] == CONTENT[:5]
    assert calls[0]["initial_sidecar"] == b"binary-resume-bitmap-without-URLs"


def test_hub_partial_moves_only_with_explicit_opt_in(monkeypatch, setup):
    setup.hub.mkdir(parents=True)
    previous = setup.hub / f"name.{setup.entry.lfs.sha256}.incomplete"
    previous.write_bytes(CONTENT[:7])
    calls = fake_aria(monkeypatch, setup)
    download(setup, migrate_partial=True)
    assert calls[0]["initial_partial"] == CONTENT[:7] and not previous.exists()


def test_no_migration_without_flag(monkeypatch, setup):
    setup.hub.mkdir(parents=True)
    previous = setup.hub / f"name.{setup.entry.lfs.sha256}.incomplete"
    previous.write_bytes(CONTENT[:7])
    calls = fake_aria(monkeypatch, setup)
    download(setup)
    assert calls[0]["initial_partial"] is None and previous.read_bytes() == CONTENT[:7]


def test_live_hub_lock_prevents_transfer_or_migration(monkeypatch, setup):
    setup.hub.mkdir(parents=True)
    previous = setup.hub / f"name.{setup.entry.lfs.sha256}.incomplete"
    previous.write_bytes(CONTENT[:7])
    calls = fake_aria(monkeypatch, setup)
    with (setup.hub / "model.safetensors.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="downloader still owns"):
            download(setup, migrate_partial=True)
    assert not calls and previous.read_bytes() == CONTENT[:7] and not setup.partial.exists()


@pytest.mark.parametrize("bad_path", ["symlink-stage", "symlink-partial", "hardlink-partial", "orphan-sidecar", "oversized"])
def test_resume_paths_are_owned_and_bounded(monkeypatch, setup, bad_path):
    setup.stage.parent.mkdir(parents=True)
    elsewhere = setup.project / "elsewhere"
    elsewhere.mkdir()
    if bad_path == "symlink-stage":
        setup.stage.symlink_to(elsewhere, target_is_directory=True)
    else:
        setup.stage.mkdir()
        if bad_path == "symlink-partial":
            setup.partial.symlink_to(elsewhere / "payload")
        elif bad_path == "hardlink-partial":
            target = elsewhere / "payload"
            target.write_bytes(CONTENT[:2])
            setup.partial.hardlink_to(target)
        elif bad_path == "orphan-sidecar":
            setup.sidecar.write_bytes(b"bitmap")
        else:
            setup.partial.write_bytes(CONTENT * 2)
    calls = fake_aria(monkeypatch, setup)
    with pytest.raises(ValueError):
        download(setup)
    assert not calls and not setup.final.exists()


@pytest.mark.parametrize("connections", [0, 17, True, 1.5])
def test_connection_count_is_strictly_bounded(monkeypatch, setup, connections):
    calls = fake_aria(monkeypatch, setup)
    with pytest.raises(ValueError, match="connections"):
        download(setup, connections=connections)
    assert not calls


def test_ambiguous_or_symlink_hub_partial_is_not_migrated(monkeypatch, setup):
    setup.hub.mkdir(parents=True)
    old = setup.hub / f"first.{setup.entry.lfs.sha256}.incomplete"
    old.symlink_to(setup.project / "outside-cache")
    calls = fake_aria(monkeypatch, setup)
    with pytest.raises(ValueError, match="symlinks"):
        download(setup, migrate_partial=True)
    assert old.is_symlink() and not calls


def test_snapshot_outside_fixed_revision_is_rejected(monkeypatch, setup):
    setup.snapshot = setup.project / "other"
    calls = fake_aria(monkeypatch, setup)
    with pytest.raises(ValueError, match="fixed task-owned"):
        download(setup)
    assert not calls


def install_fake_hub(monkeypatch, setup, **overrides):
    calls = []
    metadata = SimpleNamespace(commit_hash=REVISION, size=setup.entry.size, etag=setup.entry.lfs.sha256,
                               location=SIGNED_URL)
    for key, value in overrides.items():
        setattr(metadata, key, value)
    hub = ModuleType("huggingface_hub")
    hub.constants = SimpleNamespace(HF_DEBUG=True)
    def hub_url(repository, filename, **kwargs):
        calls.append(("url", repository, filename, kwargs))
        return f"{kwargs['endpoint']}/{repository}/resolve/{kwargs['revision']}/{filename}"
    def get_metadata(url, **kwargs):
        calls.append(("metadata", url, kwargs))
        return metadata
    hub.hf_hub_url, hub.get_hf_file_metadata = hub_url, get_metadata
    utils = ModuleType("huggingface_hub.utils")
    utils.logging = SimpleNamespace(set_verbosity_error=lambda: None)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "huggingface_hub.utils", utils)
    return hub, calls


def test_hub_auth_is_only_on_fixed_endpoint_and_never_given_to_cdn(monkeypatch, setup):
    monkeypatch.setenv("HF_ENDPOINT", "https://untrusted.example")
    monkeypatch.setenv("HF_TOKEN", SECRET)
    monkeypatch.setenv("HF_DEBUG", "1")
    hub, calls = install_fake_hub(monkeypatch, setup)
    assert assets.authorized_cosmos_url(assets.COSMOS_REPOSITORY, REVISION, setup.entry) == SIGNED_URL
    assert hub.constants.HF_DEBUG is False
    assert calls[1][1].startswith("https://huggingface.co/nvidia/Cosmos-Reason2-2B/resolve/" + REVISION)
    assert calls[1][2] == {"token": True, "timeout": 60, "endpoint": "https://huggingface.co"}
    assert len(calls) == 2 and SECRET not in repr(calls)


@pytest.mark.parametrize("overrides", [{"commit_hash": "b" * 40}, {"etag": "0" * 64}, {"size": 1},
    {"location": "https://evil.example/file?secret=x"}, {"location": "http://cdn.hf.co/file"},
    {"location": "https://hf.co/file\n  header=Authorization: secret"},
    {"location": "https://user:secret@cdn.hf.co/file"}, {"location": "https://hf.co/file#fragment"}])
def test_metadata_or_redirect_mismatch_is_rejected(monkeypatch, setup, overrides):
    install_fake_hub(monkeypatch, setup, **overrides)
    with pytest.raises(ValueError):
        assets.authorized_cosmos_url(assets.COSMOS_REPOSITORY, REVISION, setup.entry)


def test_metadata_error_does_not_expose_sensitive_request(monkeypatch, setup):
    hub, _ = install_fake_hub(monkeypatch, setup)
    def broken(*_, **__):
        raise RuntimeError(SECRET + " " + SIGNED_URL)
    hub.get_hf_file_metadata = broken
    with pytest.raises(RuntimeError) as error:
        assets.authorized_cosmos_url(assets.COSMOS_REPOSITORY, REVISION, setup.entry)
    assert SECRET not in str(error.value) and SIGNED_URL not in str(error.value)
    assert error.value.__suppress_context__


def test_already_verified_destination_needs_no_download(monkeypatch, setup):
    setup.final.parent.mkdir(parents=True)
    setup.final.write_bytes(CONTENT)
    calls = fake_aria(monkeypatch, setup)
    download(setup)
    assert not calls
