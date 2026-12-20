"""Seal and read a local Docker candidate with no pulled image, started container or registry."""

from hashlib import sha256
import io
import json
from types import SimpleNamespace
import subprocess
import sys
import tarfile

import pytest

from scripts.dev import image_promotion as promotion, local_image_store as store, offline_docker as docker
from scripts.dev.release_oci import checksum


def streamed(row, *, fault=None):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as tar:
        def add(key, data):
            member = tarfile.TarInfo(key)
            member.size = len(data)
            if fault == "link":
                member.type = tarfile.SYMTYPE
                member.linkname = "elsewhere"
            tar.addfile(member, io.BytesIO(data))

        add("manifest.json", b'["untrusted"]')
        for key, content in row.objects.items():
            if key != row.receipt["local_id"]:
                if fault == "missing":
                    continue
                if fault == "layer":
                    content += b"."
            elif fault == "config":
                content += b"."
            add("blobs/sha256/" + key[7:], content)
            if fault == "duplicate":
                add("blobs/sha256/" + key[7:], content)
    output.seek(0)
    return output


@pytest.fixture
def image(tmp_path, monkeypatch):
    root = tmp_path / "candidates"
    root.mkdir()
    base = [b"root\n" * 500, b"changes\n" * 300]
    layers = list(map(checksum, [*base, base[0]]))
    commit = "b" * 40
    cfg = store.encode({
        "architecture": "amd64", "os": "linux", "rootfs": {"type": "layers", "diff_ids": layers},
        "config": {"User": "1000:1000", "Labels": {"org.opencontainers.image.revision": commit}},
    })
    definition = b"FROM scratch"
    local = {
        "schema": "sim-platform-local-image.v1", "role": "web", "source_commit": commit, "local_id": checksum(cfg),
        "local_tag": "sim-platform-build/web:build-20260101-g" + commit[:12] + "-0123456789ab",
        "dockerfile": "config/kubernetes/images/Dockerfile.web", "target": None,
        "dockerfile_sha256": sha256(definition).hexdigest(),
    }
    row = SimpleNamespace(root=root, receipt=local, layers=layers,
                          objects={checksum(b): b for b in [*base, cfg]},
                          catalog={"web": {"dockerfile": local["dockerfile"]}}, fault=None, calls=[])
    monkeypatch.setattr(promotion, "committed_file", lambda commit, name: definition)
    monkeypatch.setattr(docker, "require_local_engine", lambda: None)

    def inspect(tag):
        assert tag == local["local_tag"]
        assert checksum(row.objects[local["local_id"]]) == local["local_id"]
        if row.fault == "initial" or row.fault == "moved" and row.calls:
            return None
        return local["local_id"], "linux/amd64", list(reversed(layers[:-1])) if row.fault == "order" else layers

    class Save:
        def __init__(self, cmd, stdout):
            assert cmd == ["docker", "image", "save", local["local_id"]] and stdout == subprocess.PIPE
            self.stdout = streamed(row, fault=row.fault)
            row.calls.append(cmd)

        def wait(self):
            return int(row.fault == "status")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.stdout.close()

    monkeypatch.setattr(docker, "inspect_local", inspect)
    monkeypatch.setattr(subprocess, "Popen", Save)
    return row


def seal(image, **changes):
    return store.seal(image.root, {**image.receipt, **changes}, 2**20, 0)


@pytest.mark.parametrize("nested", [False, True])
def test_unverified_private_build_cannot_be_sealed(image, tmp_path, monkeypatch, nested):
    parent = tmp_path / ".build-pending-interrupted"
    if nested:
        parent /= "subdir"
    parent.mkdir(parents=True)
    source = parent / "unverified"
    result = tmp_path / "build.json"
    raw = store.encode(image.receipt)
    source.write_bytes(raw)
    monkeypatch.setattr(sys, "argv", [
        "store", "--store", str(image.root), "--max-tar-bytes", str(2**20),
        "--min-free-bytes", "0", "--output", str(result), "--receipt", str(source),
        "--receipt-sha256", sha256(raw).hexdigest(),
    ])
    with pytest.raises(SystemExit) as exc:
        store.main()
    assert exc.value.code == 2 and not image.calls
    assert source.read_bytes() == raw and not result.exists()


def test_cli_seals_and_independently_verifies_the_layout(image, tmp_path, monkeypatch, capsys):
    source = tmp_path / "local.json"
    result = tmp_path / "build.json"
    source.write_bytes(store.encode(image.receipt))
    common = ["store", "--store", str(image.root), "--max-tar-bytes", str(2**20)]
    for path, args in [(source, ["--min-free-bytes", "0", "--output", str(result)]), (result, ["--verify"])]:
        before = path.read_bytes()
        monkeypatch.setattr(sys, "argv", [*common, "--receipt", str(path),
                                         "--receipt-sha256", sha256(before).hexdigest(), *args])
        store.main()
        assert path.read_bytes() == before
        info = capsys.readouterr().out
    doc = json.loads(result.read_bytes())
    checked = json.loads(info)
    assert doc["local_id"] != doc["manifest_digest"] and doc["manifest_digest"] == checked["manifest"]
    assert doc["local_id"] == checked["config"] and checked["diff_ids_checked"] and checked["layers"] == 3
    assert len(image.calls) == 1 and doc == seal(image)
    assert len(list((image.root / "blobs/sha256").glob("*/*"))) == 4
    base = image.root / "manifests/web" / doc["manifest_digest"][7:]
    for p in (base / "blobs/sha256").iterdir():
        assert p.samefile(image.root / "blobs/sha256" / p.name[:2] / p.name)
        assert sha256(p.read_bytes()).hexdigest() == p.name
    monkeypatch.setattr(sys, "argv", [*common, "--receipt", str(source), "--receipt-sha256", "0" * 64, "--verify"])
    with pytest.raises(SystemExit):
        store.main()


@pytest.mark.parametrize("fault", ["initial", "moved", "order", "layer", "missing", "config", "duplicate", "status", "link"])
def test_partial_or_changed_export_does_not_create_a_candidate(image, fault):
    image.fault = fault
    with pytest.raises(ValueError):
        seal(image)
    assert not (image.root / "manifests").exists()


@pytest.mark.parametrize("fault", ["space", "unstaged", "check", "tag", "indirect", "unrelated", "zero", "overrun"])
def test_store_and_build_scope_are_explicit(image, fault, tmp_path):
    limit, reserve = 2**20, 0
    if fault == "space":
        reserve = 2**63
    elif fault == "check":
        image.receipt["build_check"] = {}
    elif fault == "tag":
        image.receipt["local_tag"] = "other.invalid/image:tag"
    elif fault == "unstaged":
        image.receipt["schema"] = "sim-platform-staged-materials.v1"
    elif fault == "indirect":
        link = tmp_path / "redirect"
        link.symlink_to(image.root, target_is_directory=True)
        image.root = link
    elif fault == "unrelated":
        (image.root / "do-not-change").write_text("original")
    elif fault == "zero":
        limit = 0
    elif fault == "overrun":
        limit = 128
    with pytest.raises(ValueError):
        store.seal(image.root, image.receipt, limit, reserve)
    assert not (image.root / "manifests").exists()
    assert bool(image.calls) == (fault == "overrun")


def test_same_size_corruption_is_detected_without_repairing_original(image):
    receipt = seal(image)
    origin = store.StoredImage(image.root, receipt)
    path, _ = origin.image.layers[0]
    before = path.read_bytes()
    changed = bytes([before[0] ^ 1]) + before[1:]
    path.write_bytes(changed)
    with pytest.raises(ValueError):
        origin.verify(2**20)
    with pytest.raises(ValueError, match="conflicting content"):
        seal(image)
    assert path.read_bytes() == changed
    with pytest.raises(ValueError):
        origin.manifest(origin.source, image.receipt["local_id"])
    with pytest.raises(ValueError), origin.open_blob(origin.source, receipt["manifest_digest"], 0):
        pass


def test_copy_preserves_digest_and_requires_explicit_source(image, monkeypatch):
    receipt = seal(image)
    cfg = {"candidate": {"pull": "private.invalid:5000"}}
    seen = []
    candidate = SimpleNamespace(url="https://private.invalid:5000")

    def copy(source, digest, dest, tag, *, origin):
        assert source == dest == "sim-platform-build/web"
        actual, media, raw = origin.manifest(source, digest)
        assert checksum(raw) == actual == digest == receipt["manifest_digest"]
        doc = json.loads(raw)
        assert doc["mediaType"] == media and doc["config"]["digest"] == receipt["local_id"]
        for blob in [doc["config"], *doc["layers"]]:
            with origin.open_blob(source, blob["digest"], blob["size"]) as stream:
                data = stream.read()
            assert len(data) == blob["size"] and checksum(data) == blob["digest"]
        seen.append((digest, media, raw))

    candidate.manifest = lambda repo, tag, **kw: seen[0] if seen else None
    candidate.copy = copy
    monkeypatch.setattr(promotion, "client", lambda config: candidate)
    with pytest.raises(ValueError, match="oci-store"):
        promotion.stage(cfg, receipt, image.catalog)
    with pytest.raises(ValueError, match="oci-store"):
        promotion.stage(cfg, receipt, image.catalog, oci_store=image.root, archive_registry="other")
    assert not seen
    result = promotion.stage(cfg, receipt, image.catalog, oci_store=image.root)
    assert len(seen) == 1 and result == "private.invalid:5000/sim-platform-build/web@" + receipt["manifest_digest"]
