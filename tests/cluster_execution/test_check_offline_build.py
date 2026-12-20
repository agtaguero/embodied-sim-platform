"""The material store, its OCI layouts and the active Docker image store are separate checks."""

from hashlib import sha256
import json
from types import SimpleNamespace
import subprocess
import sys

import pytest

from scripts.dev import build_capability_image as build, check_offline_build as check, offline_oci as oci
from scripts.dev import plan_image_updates as updates


def raw(value):
    return json.dumps(value).encode()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return sha256(data).hexdigest()


def layout(root, *, direct=False, architecture="amd64", duplicate=False):
    base = root / "manifests/first/images/python"
    location = base / "blobs/sha256"

    def blob(content, media):
        digest = sha256(content).hexdigest()
        save(location / digest, content)
        return {"digest": "sha256:" + digest, "size": len(content), "mediaType": media}

    layer = blob(b"compressed", "application/vnd.oci.image.layer.v1.tar+gzip")
    config = blob(raw({
        "architecture": architecture, "os": "linux",
        "rootfs": {"type": "layers", "diff_ids": ["sha256:" + "f" * 64]},
    }), "application/vnd.oci.image.config.v1+json")
    contents = raw({"schemaVersion": 2, "mediaType": oci.MANIFEST[0], "layers": [layer], "config": config})
    manifest = blob(contents, oci.MANIFEST[0])
    manifest["platform"] = {"os": "linux", "architecture": "amd64"}
    index = {"schemaVersion": 2, "mediaType": oci.INDEX[0], "manifests": [manifest]}
    save(base / "index.json", raw(index))
    save(base / "oci-layout", raw({"imageLayoutVersion": "1.0.0"}))
    other = dict(manifest, platform={"os": "linux", "architecture": "arm64"})
    source = contents if direct else raw(dict(index, manifests=[manifest, manifest if duplicate else other]))
    digest = sha256(source).hexdigest()
    upstream = root / "blobs/sha256" / digest[:2] / digest
    save(upstream, source)
    return SimpleNamespace(
        ref="test.invalid/python@sha256:" + digest, layer=location / layer["digest"][7:],
        config=config["digest"], upstream=upstream, manifest=location / manifest["digest"][7:],
        folder=base, record={"batch": "first", "location": "images/python", "manifest": manifest["digest"]},
    )


@pytest.mark.parametrize("direct", [False, True])
def test_metadata_layer_size_and_optional_content_checks(tmp_path, direct, monkeypatch):
    image = layout(tmp_path, direct=direct)
    assert oci.inspect_base(tmp_path, image.ref, image.record)["layer_digests_checked"] is False
    summary = oci.inspect_base(tmp_path, image.ref, image.record, verify_layers=True)
    assert summary["config"] == image.config
    assert summary["layer_digests_checked"] and summary["layer_bytes"] == 10
    previous = image.layer.stat()
    image.layer.write_bytes(b"x" * 10)
    with monkeypatch.context() as patch:
        stat = type(image.layer).stat
        patch.setattr(type(image.layer), "stat", lambda p, **kw: previous if p == image.layer else stat(p, **kw))
        assert not oci.inspect_base(tmp_path, image.ref, image.record)["layer_digests_checked"]
        with pytest.raises(ValueError, match="layer digest"):
            oci.inspect_base(tmp_path, image.ref, image.record, verify_layers=True)
    image.layer.write_bytes(b"short")
    with pytest.raises(ValueError, match="size mismatch"):
        oci.inspect_base(tmp_path, image.ref, image.record)


@pytest.mark.parametrize("target", ["upstream", "manifest", "symlink", "platform", "duplicate", "traversal", "substitute"])
def test_refuse_misdirected_or_changed_oci_inputs(tmp_path, target):
    image = layout(tmp_path, architecture="arm64" if target == "platform" else "amd64", duplicate=target == "duplicate")
    if target == "upstream":
        image.upstream.write_bytes(image.upstream.read_bytes() + b"\n")
    if target == "manifest":
        image.manifest.write_bytes(b"x" * image.manifest.stat().st_size)
    if target == "symlink":
        image.layer.rename(tmp_path / "real")
        image.layer.symlink_to(tmp_path / "real")
    if target == "traversal":
        image.record["location"] = "images/../images/python"
    if target == "substitute":
        image.record["manifest"] = image.config
    with pytest.raises(ValueError):
        oci.inspect_base(tmp_path, image.ref, image.record)


@pytest.fixture
def batch(tmp_path, monkeypatch):
    root = tmp_path / "materials"
    image = layout(root)
    catalog = root / "manifests/second/catalog.json"
    order = catalog.with_name("inputs.json")
    package = b"wheel"
    digest = sha256(package).hexdigest()
    path = "blobs/sha256/" + digest[:2] + "/" + digest
    save(root / path, package)
    checksum = save(catalog, raw({
        "schema": "sim-local.materials-catalog.v1", "batch": "second",
        "objects": {digest: {"path": path, "bytes": len(package)}},
        "items": {"one": {"state": "cached", "kind": "wheel", "filename": "foo-1-py3-none-any.whl",
                          "blob_sha256": digest, "expected_sha256": digest}},
    }))
    pin = save(order, raw({
        "platform": "linux/amd64", "known_bases": {image.ref: image.record},
        "material_catalog": "manifests/second/catalog.json", "catalog_sha256": checksum,
        "source_commit": "a" * 40,
    }))
    repo = tmp_path / "repo"
    repo.mkdir()
    build.git(repo, "init", "--quiet", "--template=")
    roles = {"worker-data": {"dockerfile": updates.IMAGES + "Dockerfile.platform", "target": "cpu-data"},
             "bench-libero": {"dockerfile": updates.IMAGES + "legacy"}}
    save(repo / updates.CATALOG, raw(roles))
    save(repo / updates.WORKSTATION, raw({"current": {"images": roles}}))
    save(repo / updates.LOCKS / "platform-roles.json", raw({
        "runtime": ["foo"], "resource": ["extra"], "development": ["tests"],
    }))
    save(repo / updates.LOCKS / "local.lock.txt", "".join(
        f"{k}==1 --hash=sha256:{digest}\n" for k in ("foo", "extra", "tests")).encode())
    build.git(repo, "add", "--all")
    build.git(repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "offline inputs")
    monkeypatch.setattr(build, "ROOT", repo)
    return SimpleNamespace(root=root, order=order, catalog=catalog, image=image, path=root / path, pin=pin, repo=repo)


def cli(batch, monkeypatch, capsys, *args, expected=0):
    monkeypatch.setattr(sys, "argv", ["check", "--inputs", str(batch.order), "--inputs-sha256", batch.pin, *args])
    assert check.main() == expected
    return json.loads(capsys.readouterr().out)


def test_cli_separates_recipe_index_and_staging(batch, monkeypatch, capsys):
    monkeypatch.setattr(check, "_docker", lambda *args: pytest.fail("unexpected Docker access"))
    batch.path.write_bytes(b"torn")
    report = cli(batch, monkeypatch, capsys, "--python-image", batch.image.ref, "--verify-layers", expected=1)
    assert report["blocked"] == ["bench-libero"]
    assert report["roles"]["bench-libero"]["blockers"] == ["no-independent-build"]
    assert report["source_commit"] == build.git(batch.repo, "rev-parse", "HEAD") != report["inputs_source_commit"]
    assert report["requirements"] == 1 and not report["not_indexed"]
    assert not report["built"] and not report["package_payloads_checked"]
    assert report["docker_driver"] == "not-checked"
    args = ("--role", "worker-data")
    unbound = cli(batch, monkeypatch, capsys, *args, expected=1)
    assert unbound["roles"]["worker-data"]["blockers"] == ["unbound:PYTHON_IMAGE"]
    unknown = cli(batch, monkeypatch, capsys, *args, "--python-image", "test.invalid/other@sha256:" + "0" * 64, expected=1)
    assert unknown["roles"]["worker-data"]["blockers"] == ["archive-missing:PYTHON_IMAGE"]
    cli(batch, monkeypatch, capsys, *args, "--python-image", batch.image.ref)
    batch.image.layer.unlink()
    invalid = cli(batch, monkeypatch, capsys, *args, "--python-image", batch.image.ref, expected=1)
    assert invalid["roles"]["worker-data"]["blockers"] == ["archive-invalid:PYTHON_IMAGE"]


def test_batch_inputs_require_a_separate_digest_and_matching_catalog(batch):
    with pytest.raises(ValueError, match="input digest"):
        check.open_inputs(batch.order, "a" * 64)
    batch.catalog.write_bytes(b"{}")
    with pytest.raises(ValueError, match="catalog digest"):
        check.open_inputs(batch.order, batch.pin)
    index = json.loads(batch.order.read_bytes())
    digest = save(batch.order, raw(dict(index, material_catalog="manifests/../catalog.json")))
    with pytest.raises(ValueError, match="in this store"):
        check.open_inputs(batch.order, digest)


def test_absent_release_does_not_pass_even_with_a_good_archive(batch, monkeypatch, capsys):
    index = json.loads(batch.order.read_bytes())
    catalog = json.loads(batch.catalog.read_bytes())
    index["catalog_sha256"] = save(batch.catalog, raw(dict(catalog, items={})))
    batch.pin = save(batch.order, raw(index))
    result = cli(batch, monkeypatch, capsys, "--role", "worker-data", "--python-image", batch.image.ref, expected=1)
    assert result["not_indexed"] == 1
    assert result["roles"]["worker-data"]["blockers"] == ["not-indexed"]
    assert result["roles"]["worker-data"]["missing"] == ["wheel/foo==1"]


@pytest.mark.parametrize("outcome", [
    "visible", "unsupported-driver", "not-running", "missing", "wrong-platform", "wrong-config", "unavailable",
])
def test_docker_probe_is_opt_in_and_uses_exact_pinned_reference(batch, monkeypatch, capsys, outcome):
    calls = []

    def probe(*args):
        calls.append(args)
        if args == ("buildx", "inspect"):
            driver = "docker-container" if outcome == "unsupported-driver" else "docker"
            status = "stopped" if outcome == "not-running" else "running"
            return subprocess.CompletedProcess(args, 0, f"Driver: {driver}\nStatus: {status}")
        assert args == ("image", "inspect", "--format", "{{.Os}}/{{.Architecture}} {{.Id}}", "--", batch.image.ref)
        if outcome == "unavailable":
            raise subprocess.TimeoutExpired(args, 15)
        if outcome == "missing":
            return subprocess.CompletedProcess(args, 1, "", "Error: No such image")
        os = "linux/arm64" if outcome == "wrong-platform" else "linux/amd64"
        config = "sha256:" + "9" * 64 if outcome == "wrong-config" else batch.image.config
        return subprocess.CompletedProcess(args, 0, os + " " + config)

    monkeypatch.setattr(check, "_docker", probe)
    result = cli(batch, monkeypatch, capsys, "--role", "worker-data", "--python-image", batch.image.ref,
                 "--check-docker", expected=int(outcome != "visible"))
    if outcome in {"unsupported-driver", "not-running"}:
        assert result["docker_driver"] == outcome and len(calls) == 1
    else:
        assert result["bases"][batch.image.ref]["docker"] == outcome and len(calls) == 2
    assert not result["built"] and not result["deployed"]
