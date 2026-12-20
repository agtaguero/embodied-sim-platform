"""Offline Docker must preserve the pinned image and never replace an unrelated tag."""

import gzip
from hashlib import sha256
import io
import json
import os
import subprocess
import sys
import tarfile

import pytest

from scripts.dev import offline_docker as docker, offline_oci as oci
from tests.cluster_execution.test_check_offline_build import layout


@pytest.fixture
def base(tmp_path, monkeypatch, isolated_engine_lock):
    layers = [b"first" * 1024, b"second" * 512, b"first" * 1024]
    data = [(gzip.compress(b, mtime=0), sha256(b).hexdigest()) for b in layers]
    source = layout(tmp_path, streams=data)
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setattr(docker, "engine_root", lambda: tmp_path)
    return source, oci.resolve_base(tmp_path, source.ref, source.record), layers


def test_load_verifies_archive_bytes_platform_and_order_then_reuses(tmp_path, base, monkeypatch):
    source, image, layers = base
    loaded = []
    expected = docker.local_tag(source.record["manifest"])

    def run(cmd, **kwargs):
        if cmd[:3] == ["docker", "image", "inspect"]:
            assert cmd[-1] == expected
            if not loaded:
                return subprocess.CompletedProcess(cmd, 1, "", "No such image: " + expected)
            return subprocess.CompletedProcess(cmd, 0, image.config + " linux/amd64 " + json.dumps(image.diff_ids), "")
        assert cmd == ["docker", "image", "load"] and not loaded
        with tarfile.open(fileobj=kwargs["stdin"]) as package:
            def contents(path):
                return package.extractfile(path).read()
            info, = json.loads(contents("manifest.json"))
            assert info["RepoTags"] == [expected]
            assert contents(info["Config"]) == image.config_bytes
            assert sha256(image.config_bytes).hexdigest() == source.config[7:]
            assert [contents(x) for x in info["Layers"]] == layers
            assert len(set(package.getnames())) == len(layers) + 2
        loaded.append(expected)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", run)
    size = sum(map(len, layers))
    result = docker.load(image, source.ref, tmp_path, 1, size)
    assert result["action"] == "loaded" and result["archive_checked"]
    assert result["uncompressed_layer_bytes"] == size and result["config"] == source.config
    source.layer.write_bytes(b"corruption")  # Local reuse is not a second verification of the archive.
    result = docker.load(image, source.ref, tmp_path, 1, size)
    assert result["action"] == "reused" and not result["archive_checked"]
    assert loaded == [expected]


@pytest.mark.parametrize("reason", ["occupied", "moved", "failed-inspect", "changed", "order", "wrong-engine",
                                   "overrun", "reserve", "zero-budget", "other-platform", "scratch-link"])
def test_load_fails_before_docker_mutation(tmp_path, base, monkeypatch, reason):
    source, image, layers = base
    plan = iter([None, "occupied"] if reason == "moved" else [reason])
    reserve, limit, scratch = 0, sum(map(len, layers)), tmp_path
    if reason == "wrong-engine":
        monkeypatch.setenv("DOCKER_HOST", "tcp://docker.invalid:2376")
    elif reason == "overrun":
        limit -= 1
    elif reason == "zero-budget":
        limit = 0
    elif reason == "reserve":
        reserve = 2**63
    elif reason == "changed":
        source.layer.write_bytes(gzip.compress(b"wrong" * 1024, mtime=0))
    elif reason == "scratch-link":
        scratch = tmp_path / "link"
        scratch.symlink_to(tmp_path, target_is_directory=True)

    def invoke(cmd, **kwargs):
        assert cmd[:3] == ["docker", "image", "inspect"]
        expected = next(plan)
        if expected == "failed-inspect":
            return subprocess.CompletedProcess(cmd, 1, "", "Cannot connect to Docker")
        if expected in {"occupied", "order", "other-platform"}:
            config = "sha256:" + "0" * 64 if expected == "occupied" else image.config
            platform = "linux/arm64" if expected == "other-platform" else "linux/amd64"
            diff_ids = sorted(image.diff_ids) if expected == "order" else image.diff_ids
            return subprocess.CompletedProcess(cmd, 0, f"{config} {platform} {json.dumps(diff_ids)}", "")
        return subprocess.CompletedProcess(cmd, 1, "", "No such object")

    monkeypatch.setattr(subprocess, "run", invoke)
    with pytest.raises(ValueError):
        docker.load(image, source.ref, scratch, reserve, limit)


@pytest.mark.parametrize("case", ["scratch", "docker", "same-disk", "late", "changed-device"])
def test_load_checks_both_disks_and_rechecks_before_loading(tmp_path, base, monkeypatch, case):
    source, image, layers = base
    size = sum(map(len, layers))
    extra = len(image.config_bytes) + (len(layers) + 4) * 2048 + tarfile.RECORDSIZE
    reserve = 150
    engine = tmp_path / "engine"
    engine.mkdir()
    monkeypatch.setattr(docker, "engine_root", lambda: engine)
    reads = []

    def space(path):
        reads.append(path)
        if case == "same-disk":
            return 1, reserve + 3 * size + 2 * extra - 1
        if path == tmp_path:
            return 1, 0 if case == "scratch" else reserve + 2 * size + extra
        assert path == engine
        second = reads.count(path) > 1
        if case == "changed-device" and second:
            return 3, 10**10
        return 2, 0 if case == "docker" or case == "late" and second else reserve + 2 * size + extra

    monkeypatch.setattr(docker, "filesystem", space)
    monkeypatch.setattr(docker, "inspect_local", lambda tag: None)
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("Should not load an image"))
    with pytest.raises(ValueError, match="space|filesystem"):
        docker.load(image, source.ref, tmp_path, reserve, size)
    assert reads.count(engine) == (2 if case in {"late", "changed-device"} else 1)


def test_base_load_and_build_hold_the_same_engine_lock_across_processes(tmp_path, base, monkeypatch, isolated_engine_lock):
    from scripts.dev import build_staged_image as build

    source, image, layers = base
    state = []
    monkeypatch.setattr(docker, "inspect_local", lambda _: state[0] if state else None)
    original = subprocess.run

    def run(cmd, **kwargs):
        assert cmd == ["docker", "image", "load"] and not state
        fd, = kwargs["pass_fds"]
        check = """from scripts.dev import offline_docker as docker
import sys
docker.ENGINE_LOCK = bytes.fromhex(sys.argv[1])
with docker.engine_lock(int(sys.argv[2])):
    try:
        with docker.engine_lock():
            raise AssertionError('concurrent engine load')
    except BlockingIOError:
        pass
"""
        original([sys.executable, "-B", "-c", check, isolated_engine_lock.hex(), str(fd)], pass_fds=(fd,),
                 cwd=build.build.ROOT, timeout=10, check=True)
        state.append((image.config, "linux/amd64", list(image.diff_ids)))

    monkeypatch.setattr(subprocess, "run", run)
    args = image, source.ref, tmp_path, 0, sum(map(len, layers))
    with build.serial(tmp_path), pytest.raises(BlockingIOError):
        docker.load(*args)
    assert docker.load(*args)["action"] == "loaded"
    assert docker.load(*args)["action"] == "reused"
    assert len(state) == 1


def test_inherited_lock_requires_a_live_matching_socket(tmp_path):
    import socket

    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as wrong:
        wrong.bind(b"\0sim-platform.wrong." + os.urandom(16))
        with pytest.raises(ValueError, match="engine reservation"), docker.engine_lock(wrong.fileno()):
            pytest.fail("Unrelated socket is not the engine reservation")
    with (tmp_path / "file").open("xb") as raw:
        with pytest.raises(ValueError, match="engine reservation"), docker.engine_lock(raw.fileno()):
            pytest.fail("An ordinary descriptor does not reserve the engine")


@pytest.mark.parametrize("root", ["", "relative", "a\nb", "/this-path-should-be-absent-239110"])
def test_engine_filesystem_query_rejects_unusable_docker_root(monkeypatch, root):
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: root + "\n")
    with pytest.raises(ValueError, match="filesystem"):
        docker.engine_root()


def test_load_checks_identity_after_loading(tmp_path, base, monkeypatch):
    source, image, layers = base
    checks = iter([None, None, ("bad", "linux/amd64", list(image.diff_ids))])
    monkeypatch.setattr(docker, "inspect_local", lambda tag: next(checks))
    invoked = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: invoked.append(cmd))
    with pytest.raises(ValueError, match="conflicting local base"):
        docker.load(image, source.ref, tmp_path, 0, sum(map(len, layers)))
    assert invoked == [["docker", "image", "load"]]


@pytest.mark.parametrize("explicit", [False, True])
def test_remote_context_is_not_overridden_by_unix_socket_environment(monkeypatch, explicit):
    if explicit:
        monkeypatch.setenv("DOCKER_CONTEXT", "other")
        monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    else:
        monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
        monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: "ssh://other.invalid")
    with pytest.raises(ValueError, match="local Docker engine"):
        docker.require_local_engine()


def test_archive_rejects_config_or_wrong_diff_ids(base, tmp_path):
    from dataclasses import replace
    _, image, layers = base
    for bad, error in ((replace(image, config_bytes=image.config_bytes + b" "), "configuration"),
                       (replace(image, diff_ids=tuple(sorted(image.diff_ids))), "diff ID")):
        with pytest.raises(ValueError, match=error):
            docker.write_archive(io.BytesIO(), bad, tmp_path, sum(map(len, layers)))


def test_alias_contexts_deduplicate_exact_input_and_preserve_original_pin(base):
    source, image, _ = base
    args = {"PYTHON_IMAGE": source.ref, "NATIVE_PYTHON_IMAGE": source.ref}
    data = {"inputs_sha256": "a" * 64, "bindings": {source.ref: docker.binding(source.ref, image)}}
    opts, routed = docker.build_contexts(data, args)
    key = "127.0.0.1:0/sim-platform-source@" + source.ref.split("@")[1]
    assert routed == dict.fromkeys(args, key)
    assert opts == ["--build-context", key + "=docker-image://" + docker.local_tag(image.manifest)]
    assert args == dict.fromkeys(args, source.ref)


@pytest.mark.parametrize("fault", ["pin", "extra", "source", "manifest", "config", "diff_ids", "local_tag"])
def test_local_base_receipt_structure_cannot_redirect_builds(base, fault):
    source, image, _ = base
    item = docker.binding(source.ref, image)
    data = {"inputs_sha256": "a" * 64, "bindings": {source.ref: item}}
    if fault == "pin":
        data["inputs_sha256"] = 0
    elif fault == "extra":
        data["bindings"]["unexpected"] = item
    else:
        item[fault] = [] if fault == "diff_ids" else "elsewhere.invalid/image:other"
    with pytest.raises(ValueError, match="local base"):
        docker.build_contexts(data, {"PYTHON_IMAGE": source.ref})
