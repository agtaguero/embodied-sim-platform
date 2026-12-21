"""The material store, its OCI layouts and the active Docker image store are separate checks."""

from base64 import b64encode
import gzip
from hashlib import sha256, sha512
import json
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys

import pytest

from scripts.dev import build_capability_image as build, check_offline_build as check, offline_oci as oci
from scripts.dev import plan_image_release as automatic, plan_image_updates as updates
from scripts.dev import release_inventory as inventory


def raw(value):
    return json.dumps(value).encode()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return sha256(data).hexdigest()


def layout(root, *, direct=False, architecture="amd64", duplicate=False, streams=None):
    base = root / "manifests/first/images/python"
    location = base / "blobs/sha256"

    def blob(content, media):
        digest = sha256(content).hexdigest()
        save(location / digest, content)
        return {"digest": "sha256:" + digest, "size": len(content), "mediaType": media}

    streams = streams or [(b"compressed", "f" * 64)]
    layers = [blob(content, "application/vnd.oci.image.layer.v1.tar+gzip") for content, _ in streams]
    config = blob(raw({
        "architecture": architecture, "os": "linux",
        "rootfs": {"type": "layers", "diff_ids": ["sha256:" + diff for _, diff in streams]},
    }), "application/vnd.oci.image.config.v1+json")
    contents = raw({"schemaVersion": 2, "mediaType": oci.MANIFEST[0], "layers": layers, "config": config})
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
        ref="test.invalid/python@sha256:" + digest, layer=location / layers[0]["digest"][7:],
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


def test_diff_ids_bound_the_total_per_base_without_extracting_layers(tmp_path):
    raw_layers = [b"\0" * 1024, b"\1" * (2**20 + 512)]
    streams = [(gzip.compress(content, mtime=0), sha256(content).hexdigest()) for content in raw_layers]
    image = layout(tmp_path, streams=streams)
    total = sum(map(len, raw_layers))
    old = sorted(tmp_path.rglob("*"))
    args = tmp_path, image.ref, image.record
    assert not oci.inspect_base(*args, verify_layers=True)["diff_ids_checked"]
    summary = oci.inspect_base(*args, max_tar_bytes=total)
    assert summary["diff_ids_checked"] and summary["layer_digests_checked"]
    assert summary["uncompressed_layer_bytes"] == total
    assert summary["layer_bytes"] == sum(len(data) for data, _ in streams)
    with pytest.raises(ValueError, match="budget"):
        oci.inspect_base(*args, max_tar_bytes=total - 1)
    assert sorted(tmp_path.rglob("*")) == old


@pytest.mark.parametrize("fault", ["wrong-diff", "truncated", "not-gzip", "crc", "changed-header"])
def test_refuse_inconsistent_diff_ids_and_gzip_even_when_other_hash_matches(tmp_path, fault):
    content = b"A" * 1024
    stream, digest = gzip.compress(content, mtime=0), sha256(content).hexdigest()
    if fault == "wrong-diff":
        digest = "0" * 64
    elif fault == "truncated":
        stream = stream[:-2]
    elif fault == "crc":
        stream = stream[:-8] + bytes([stream[-8] ^ 1]) + stream[-7:]
    elif fault == "not-gzip":
        stream = b"not gzip"
    image = layout(tmp_path, streams=[(stream, digest)])
    assert oci.inspect_base(tmp_path, image.ref, image.record, verify_layers=True)["layer_digests_checked"]
    if fault == "changed-header":
        image.layer.write_bytes(gzip.compress(content, mtime=1))
    with pytest.raises(ValueError, match="diff ID|gzip|layer digest"):
        oci.inspect_base(tmp_path, image.ref, image.record, max_tar_bytes=1024)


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


def test_diff_id_cli_keeps_failures_local_to_the_base(batch, monkeypatch, capsys):
    monkeypatch.setattr(check, "_docker", lambda *args: pytest.fail("unexpected Docker access"))
    args = ("--role", "worker-data", "--python-image", batch.image.ref, "--verify-diff-ids")
    report = cli(batch, monkeypatch, capsys, *args, "1024", expected=1)
    assert report["roles"]["worker-data"]["blockers"] == ["archive-invalid:PYTHON_IMAGE"]
    assert "gzip" in report["bases"][batch.image.ref]["error"]
    assert report["verify_layers"] and report["max_tar_bytes"] == 1024
    with pytest.raises(SystemExit, match="2"):
        cli(batch, monkeypatch, capsys, *args, "0")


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


def change(repo, path):
    save(repo / path, b"change")
    build.git(repo, "add", "--", path)
    build.git(repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "change")
    return build.git(repo, "rev-parse", "HEAD")


def release(batch, commit, *, variant=None):
    catalog = inventory.read(batch.repo / updates.CATALOG)
    row = {"source": "site/data@sha256:" + "1" * 64, "recipe": catalog["worker-data"]["dockerfile"] + "#cpu-data"}
    if commit:
        row["source_commit"] = commit
    images = {"worker-data": row}
    if variant:
        images["worker-data/live"] = dict(row, source="site/data@sha256:" + variant * 64)
    state = inventory.advance(None, {"revision": "r2", "images": images}, "none", catalog)
    path = batch.repo.parent / "releases.json"
    save(path, raw(state))
    return str(path)


def test_compare_reports_config_and_unaffected_roles_without_querying_docker(batch, monkeypatch, capsys):
    monkeypatch.setattr(check, "_docker", lambda *args: pytest.fail("nothing to build"))
    base = build.git(batch.repo, "rev-parse", "HEAD")
    change(batch.repo, "docs/usage.md")
    chart = "config/kubernetes/chart/values.yaml"
    change(batch.repo, chart)
    report = cli(batch, monkeypatch, capsys, "--base", base, "--check-docker")
    assert report["deployment_paths"] == [chart] and report["requirements"] == 0
    assert report["selection"] == "comparison" and report["docker_driver"] == "not-checked"
    assert all(r["action"] == "unchanged" and r["base"] == base and not r["blockers"]
               for r in report["roles"].values())
    assert not report["bases"] and not report["built"]


def test_accepted_baseline_uses_exact_source_and_never_changes_the_ledger(batch, monkeypatch, capsys):
    base = build.git(batch.repo, "rev-parse", "HEAD")
    path = release(batch, base)
    initial = inventory.read(batch.repo.parent / "releases.json")
    change(batch.repo, "docs/usage.md")
    before = cli(batch, monkeypatch, capsys, "--state", path)
    assert before["roles"]["worker-data"]["action"] == "unchanged"
    assert before["release_revision"] == "r2" and before["selection"] == "accepted"
    source = "local_platform/data_assets/worker.py"
    head = change(batch.repo, source)
    report = cli(batch, monkeypatch, capsys, "--state", path, "--python-image", batch.image.ref)
    role = report["roles"]["worker-data"]
    assert report["source_commit"] == head and role["base"] == base
    assert role["action"] == "build" and role["paths"] == [source] and role["requirements"] == 1
    assert set(automatic.required(batch.repo, head, initial, ())) == {"worker-data"}
    assert inventory.read(batch.repo.parent / "releases.json") == initial
    pending = batch.repo.parent / "pending.json"
    save(pending, raw(initial))
    with pytest.raises(SystemExit, match="2"):
        cli(batch, monkeypatch, capsys, "--state", str(pending))


@pytest.mark.parametrize("source,variant,reason", [
    ("missing", None, "unavailable-build-commit"), ("unknown", None, "unknown-build-commit"),
    ("newer", None, "non-ancestor-build-commit"), ("known", "1", "active-variants"),
    ("known", "2", "multiple-active-digests"),
])
def test_indeterminate_release_history_holds_the_role(batch, monkeypatch, capsys, source, variant, reason):
    old = build.git(batch.repo, "rev-parse", "HEAD")
    head = change(batch.repo, "local_platform/shared.py")
    base = {"missing": "a" * 40, "unknown": None, "known": old, "newer": head}[source]
    state = release(batch, base, variant=variant)
    target = old if source == "newer" else head
    result = cli(batch, monkeypatch, capsys, "--state", state, "--commit", target, expected=1)
    held = result["roles"]["worker-data"]
    assert result["blocked"] == ["worker-data"] and held["action"] == "hold"
    assert held["blockers"] == [reason] and not result["requirements"] and not result["bases"]
    if source == "missing":
        assert held["unavailable_base"] == base
    with pytest.raises(ValueError, match=reason):
        automatic.required(batch.repo, target, inventory.read(Path(state)), ())


def test_same_digest_with_conflicting_origins_cannot_authorize_automatic_replacement(batch):
    old = build.git(batch.repo, "rev-parse", "HEAD")
    head = change(batch.repo, "local_platform/shared.py")
    state = inventory.read(Path(release(batch, old, variant="1")))
    state["current"]["images"]["worker-data/live"]["source_commit"] = head
    preview = updates.plan(batch.repo, head, state=state)
    assert preview["roles"]["worker-data"]["action"] == "build"
    with pytest.raises(ValueError, match="unknown-build-commit"):
        automatic.required(batch.repo, head, state, ())


def test_wrong_registered_recipe_cannot_make_an_active_role_look_unchanged(batch):
    head = build.git(batch.repo, "rev-parse", "HEAD")
    state = inventory.read(Path(release(batch, head)))
    row = state["current"]["images"]["worker-data"]
    row["recipe"] = inventory.read(batch.repo / updates.CATALOG)["bench-libero"]["dockerfile"]
    with pytest.raises(ValueError, match="build-recipe-mismatch"):
        automatic.required(batch.repo, head, state, ())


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


@pytest.fixture
def stage(batch):
    """Exercise the real builder entry point, without any image or package installation."""
    root = Path(__file__).resolve().parents[2]
    for name in ("scripts/dev/build_capability_image.py", "scripts/dev/image_materials.py", "scripts/dev/wheel_inputs.py",
                 "scripts/dev/maniskill_physics.py",
                 "scripts/dev/openpi_recipe.py", "scripts/dev/openpi_sources.py", "scripts/dev/robocasa_image.py",
                 "scripts/dev/robodojo_recipe.py", "scripts/dev/stage_robotwin.py", "scripts/dev/check_robotwin_inputs.py",
                 "scripts/dev/robotwin_toolchain.py", "scripts/dev/libero_toolchain.py",
                 "scripts/dev/offline_oci.py", "scripts/dev/offline_docker.py", "scripts/dev/release_oci.py",
                 "scripts/dev/release_inventory.py", "scripts/dev/release_registry.py",
                 updates.IMAGES + "Dockerfile.platform", updates.IMAGES + "Dockerfile.web"):
        save(batch.repo / name, (root / name).read_bytes())
    for name in build.COMMON:
        save(batch.repo / name / "placeholder", b"")
    build.git(batch.repo, "add", "--all")
    batch.head = change(batch.repo, "README.md")
    batch.dest = batch.repo.parent / "receipts"
    batch.args = ["--python-image", batch.image.ref, "--stage-directory", str(batch.dest), "--min-free-bytes", "0"]
    return batch


def extend(previous, name="new", *, root=None, **overrides):
    data = previous.read_bytes()
    extension = dict(json.loads(data), batch=name, parent_sha256=sha256(data).hexdigest(), superseded=[])
    extension.update(overrides)
    path = (root or previous.parents[2]) / "manifests" / name / "catalog.json"
    return path, save(path, raw(extension))


def test_appended_batch_supplies_missing_input_and_binds_only_the_final_catalog(stage, monkeypatch, capsys):
    monkeypatch.setattr(check, "_docker", lambda *args: pytest.fail("unexpected Docker access"))
    index = inventory.read(stage.order)
    original = inventory.read(stage.catalog)
    index["catalog_sha256"] = save(stage.catalog, raw(dict(original, items={}, objects={})))
    stage.pin = save(stage.order, raw(index))
    saved = stage.order.read_bytes(), stage.catalog.read_bytes()
    one, first = extend(stage.catalog, "third", objects=original["objects"])
    two, last = extend(one, "fourth", items=original["items"])
    args = (*stage.args, "--role", "worker-data")
    missing = cli(stage, monkeypatch, capsys, *args, expected=1)
    assert missing["not_indexed"] == 1 and not stage.dest.exists()
    report = cli(stage, monkeypatch, capsys, *args, "--extend-catalog", str(one), first,
                 "--extend-catalog", str(two), last)
    assert report["catalog_chain"] == [index["catalog_sha256"], first, last]
    assert report["catalog_sha256"] == last and report["inputs_sha256"] == stage.pin
    assert report["staged"] == ["worker-data"] and not report["built"]
    receipt = inventory.read(stage.dest / "worker-data.json")
    assert receipt["material_catalog"] == {"sha256": last, "objects": list(original["objects"])}
    assert receipt["base_images"] == {"PYTHON_IMAGE": stage.image.ref}
    assert saved == (stage.order.read_bytes(), stage.catalog.read_bytes())
    assert missing["catalog_chain"] == [index["catalog_sha256"]]


@pytest.mark.parametrize("failure", [
    "store", "link", "parent", "skipped", "wrong-digest", "replaces", "drop-item", "object", "same-name",
])
def test_catalog_extension_refuses_unrelated_or_nonadditive_inputs(stage, monkeypatch, capsys, failure):
    original = inventory.read(stage.catalog)
    previous = stage.catalog
    overrides = {}
    if failure == "store":
        overrides["root"] = stage.repo.parent / "elsewhere"
    elif failure == "parent":
        overrides["parent_sha256"] = "0" * 64
    elif failure == "skipped":
        previous, _ = extend(previous, "skipped")
    elif failure == "replaces":
        overrides["superseded"] = list(original["objects"])
    elif failure == "drop-item":
        overrides["items"] = {}
    elif failure == "object":
        objects = original["objects"]
        objects[next(iter(objects))]["bytes"] += 1
        overrides["objects"] = objects
    elif failure == "same-name":
        changed = "a" * 64
        item = dict(original["items"]["one"], blob_sha256=changed, expected_sha256=changed)
        overrides["items"] = {"one": item}
        overrides["objects"] = {**original["objects"], changed: {"bytes": 5}}
    path, pin = extend(previous, **overrides)
    if failure == "link":
        pointer = stage.root / "manifests" / "pointer"
        pointer.symlink_to(path.parent, target_is_directory=True)
        path = pointer / "catalog.json"
    if failure == "wrong-digest":
        pin = "f" * 64
    with pytest.raises(SystemExit, match="2"):
        cli(stage, monkeypatch, capsys, *stage.args, "--role", "worker-data", "--extend-catalog", str(path), pin)
    error = capsys.readouterr().err.split("error: ")[-1]
    expected = {
        "store": "same material store", "link": "same material store", "wrong-digest": "digest mismatch",
        "drop-item": "changed earlier items", "object": "changed earlier objects", "same-name": "changed earlier items",
    }.get(failure, "direct additive catalog")
    assert expected in error
    assert not stage.dest.exists()


def test_stage_uses_committed_materials_and_keeps_blockers_separate(stage, monkeypatch, capsys):
    monkeypatch.setattr(check, "docker_driver", lambda: "unavailable")
    save(stage.repo / updates.LOCKS / "local.lock.txt", b"work in progress")
    r = cli(stage, monkeypatch, capsys, *stage.args, "--check-docker", expected=1)
    assert r["blocked"] == ["bench-libero", "worker-data"]
    assert r["staged"] == ["worker-data"] and not r["package_payloads_checked"] and not r["built"]
    role = r["roles"]["worker-data"]
    assert role["blockers"] == ["docker-unavailable:PYTHON_IMAGE"]
    path, = stage.dest.iterdir()
    assert path.name == role["staging"]["receipt"] == "worker-data.json"
    assert sha256(path.read_bytes()).hexdigest() == role["staging"]["sha256"]
    receipt = json.loads(path.read_bytes())
    assert receipt["source_commit"] == stage.head and receipt["schema"] == "sim-platform-staged-materials.v1"
    assert receipt["material_catalog"]["objects"] == [sha256(b"wheel").hexdigest()]
    assert receipt["base_images"] == {"PYTHON_IMAGE": stage.image.ref}
    assert receipt["base_images_checked"] is False and receipt["target_interpreter_checked"] is False
    assert role["staging"]["object_bytes"] == 5
    with pytest.raises(SystemExit, match="2"):
        cli(stage, monkeypatch, capsys, *stage.args)
    assert json.loads(path.read_bytes()) == receipt


@pytest.mark.parametrize("status", ["visible", "missing", "unverified", "unavailable"])
def test_local_staging_binds_ordered_layers_and_probes_only_the_selected_alias(stage, monkeypatch, capsys, status):
    calls = []
    monkeypatch.setattr(check.offline_docker, "current_builder", lambda: "here")

    def probe(*args):
        assert args == ("buildx", "inspect", "here")
        return subprocess.CompletedProcess(args, int(status == "unavailable"), "Driver: docker\nStatus: running")

    def inspect(tag):
        calls.append(tag)
        if status == "missing":
            return None
        return stage.image.config, "linux/amd64", [] if status == "unverified" else ["sha256:" + "f" * 64]

    monkeypatch.setattr(check, "_docker", probe)
    monkeypatch.setattr(check.offline_docker, "inspect_local", inspect)
    r = cli(stage, monkeypatch, capsys, *stage.args, "--role", "worker-data", "--local-bases", "--check-docker",
            expected=int(status != "visible"))
    item = r["bases"][stage.image.ref]
    assert r["local_bases"] is True and r["staged"] == ["worker-data"]
    assert item["docker"] == (status if status != "unavailable" else "not-checked")
    assert calls == ([] if status == "unavailable" else [check.offline_docker.local_tag(stage.image.record["manifest"])])
    staged = inventory.read(stage.dest / "worker-data.json")
    assert staged["base_images"] == {"PYTHON_IMAGE": stage.image.ref} and not staged["base_images_checked"]
    assert staged["local_bases"] == {"inputs_sha256": stage.pin, "bindings": {stage.image.ref: item["binding"]}}


@pytest.mark.parametrize("fault", ["none", "cold", "warm", "existing", "replaced", "wrong-output", "no-config", "wrong-parent",
                                    "missing", "wrong-pin", "stage-type", "extra-field"])
def test_local_build_routes_pinned_references_to_verified_tags_only(stage, monkeypatch, capsys, fault, isolated_engine_lock):
    output = stage.repo.parent / "output.json"
    cli(stage, monkeypatch, capsys, *stage.args, "--role", "worker-data", "--local-bases")
    staged = inventory.read(stage.dest / "worker-data.json")
    item = staged["local_bases"]["bindings"][stage.image.ref]
    identity = "sha256:" + "a" * 64
    calls = []
    original = subprocess.run

    def run(cmd, **kwargs):
        if cmd[0] != "docker":
            return original(cmd, **kwargs)
        if cmd[1:3] == ["buildx", "inspect"]:
            assert cmd[-1] == "here"
            return subprocess.CompletedProcess(cmd, 0, "Driver: docker\n")
        if cmd[1:3] == ["image", "inspect"]:
            assert calls and cmd[-1] == calls[0]
            return subprocess.CompletedProcess(cmd, 0, identity)
        assert cmd[1:3] == ["buildx", "build"]
        assert {"--network=none", "--pull=false", "--platform=linux/amd64", "SIM_BUILD_OFFLINE=1"} <= set(cmd)
        assert cmd[cmd.index("--builder") + 1] == "here"
        ref = "127.0.0.1:0/sim-platform-source@" + stage.image.ref.split("@")[1]
        assert cmd[cmd.index("--build-context") + 1] == ref + "=docker-image://" + item["local_tag"]
        assert "PYTHON_IMAGE=" + ref in cmd and stage.image.ref not in " ".join(cmd)
        calls.append(cmd[cmd.index("--tag") + 1])
        metadata = {"containerimage.digest": "sha256:" + "c" * 64}
        if fault != "no-config":
            metadata["containerimage.config.digest"] = identity if fault != "wrong-output" else "sha256:" + "b" * 64
        save(Path(cmd[cmd.index("--metadata-file") + 1]), raw(metadata))
        return subprocess.CompletedProcess(cmd, 0)

    def inspect(tag):
        if tag == item["local_tag"]:
            if fault == "missing":
                return None
            return item["config"], "linux/amd64", [] if calls and fault == "replaced" else item["diff_ids"]
        if not calls and fault != "existing":
            return None
        return identity, "linux/amd64", [] if fault == "wrong-parent" else item["diff_ids"] + ["sha256:" + "d" * 64]

    monkeypatch.setattr(check.offline_docker, "current_builder", lambda: "here")
    monkeypatch.setattr(check.offline_docker, "inspect_local", inspect)
    monkeypatch.setattr(subprocess, "run", run)
    approved = dict(staged)
    if fault == "stage-type":
        approved["base_images_checked"] = 0
    if fault == "extra-field":
        approved["local_releases"] = {}
    monkeypatch.setattr(sys, "argv", ["build", "cpu-data", "--offline", "--python-image", stage.image.ref,
                                     "--expected-stage-sha256", automatic.fingerprint(approved),
                                     "--material-catalog", str(stage.catalog), "--catalog-sha256",
                                     staged["material_catalog"]["sha256"], "--receipt", str(output),
                                     "--local-bases", str(stage.order), stage.pin if fault != "wrong-pin" else "0" * 64])
    if fault in {"cold", "warm"}:
        flags = ["--cache-check", "compare"] + (["--cold"] if fault == "cold" else [])
        build.main([*sys.argv[1:], *flags])
        row = inventory.read(output)
        assert calls == [row["local_tag"]] and ":check-compare-" + fault + "-" in calls[0]
        assert row["build_check"]["layers_disabled"] is (fault == "cold")
        retry = output.with_name("retry.json")
        with pytest.raises(ValueError, match="already exists"):
            build.main([*(str(retry) if a == str(output) else a for a in sys.argv[1:]), *flags])
        assert not retry.exists() and len(calls) == 1
        return
    if fault != "none":
        with pytest.raises(ValueError) as caught:
            build.main()
        if fault in {"stage-type", "extra-field"}:
            assert "approved local build stage" in str(caught.value)
        assert not output.exists()
        assert bool(calls) == (fault in {"replaced", "wrong-output", "no-config", "wrong-parent"})
        return
    build.main()
    receipt = inventory.read(output)
    assert [receipt["local_tag"]] == calls and receipt["local_id"] == identity
    for key, obj in staged.items():
        if key not in {"schema", "base_images_checked", "target_interpreter_checked"}:
            assert receipt[key] == obj


def test_no_work_has_no_stage_side_effects_and_explicit_first_build_can_stage(stage, monkeypatch, capsys):
    monkeypatch.setattr(check, "_docker", lambda *args: pytest.fail("unexpected Docker access"))
    result = cli(stage, monkeypatch, capsys, *stage.args, "--base", stage.head)
    assert not result["staged"] and not stage.dest.exists() and not result["package_payloads_checked"]
    result = cli(stage, monkeypatch, capsys, *stage.args, "--role", "worker-data", "--verify-layers")
    assert result["package_payloads_checked"] and result["staged"] == ["worker-data"]
    assert not result["built"] and not result["deployed"]


def test_bad_web_payload_does_not_hide_independent_python_result(stage, monkeypatch, capsys):
    npm = sha512(b"node")
    digest = sha256(b"node").hexdigest()
    relative = f"blobs/sha256/{digest[:2]}/{digest}"
    save(stage.root / relative, b"torn")
    store = inventory.read(stage.catalog)
    store["objects"][digest] = {"path": relative, "bytes": 4}
    store["items"]["two"] = {"kind": "npm", "state": "cached", "expected_sha512": npm.hexdigest(),
                             "blob_sha256": digest}
    index = inventory.read(stage.order)
    index["catalog_sha256"] = save(stage.catalog, raw(store))
    stage.pin = save(stage.order, raw(index))
    save(stage.repo / "apps/web/package-lock.json", raw({"packages": {"node_modules/example": {
        "version": "1.0.0", "resolved": "https://registry.npmjs.org/example/-/example-1.0.0.tgz",
        "integrity": "sha512-" + b64encode(npm.digest()).decode(),
    }}}))
    save(stage.repo / "config/version.json", raw({}))
    catalog = inventory.read(stage.repo / updates.CATALOG)
    catalog["web"] = {"dockerfile": updates.IMAGES + "Dockerfile.web"}
    save(stage.repo / updates.CATALOG, raw(catalog))
    build.git(stage.repo, "add", "--all")
    change(stage.repo, "docs/web.md")
    report = cli(stage, monkeypatch, capsys, *stage.args, "--node-image", stage.image.ref,
                 "--web-image", stage.image.ref, "--role", "worker-data", "--role", "web", expected=1)
    assert report["not_indexed"] == 0 and report["blocked"] == ["web"]
    assert report["roles"]["web"]["blockers"] == ["staging-failed"]
    assert report["staged"] == ["worker-data"] and not report["package_payloads_checked"]
    assert [f.name for f in stage.dest.iterdir()] == ["worker-data.json"]


@pytest.mark.parametrize("field", ["source_commit", "role", "dockerfile_sha256", "base_images", "local_bases", "target",
                                   "material_catalog", "local_wheels", "base_images_checked", "manifest_digest"])
def test_stage_rechecks_child_receipt_before_publishing(stage, monkeypatch, capsys, field):
    run = subprocess.run

    def alter(args, **kw):
        result = run(args, **kw)
        if "--check-materials" in args:
            path = Path(args[args.index("--receipt") + 1])
            value = inventory.read(path)
            value[field] = {} if field in {"local_wheels", "base_images", "material_catalog"} else "changed"
            save(path, raw(value))
        return result

    monkeypatch.setattr(subprocess, "run", alter)
    report = cli(stage, monkeypatch, capsys, *stage.args, "--role", "worker-data", expected=1)
    assert not report["staged"] and report["roles"]["worker-data"]["blockers"] == ["staging-failed"]
    assert not list(stage.dest.iterdir())


@pytest.mark.parametrize("bad", ["corrupt", "capacity", "archive", "missing", "driver-code", "wheel-code"])
def test_staging_refuses_bad_inputs_without_publishing_a_receipt(stage, bad, monkeypatch, capsys):
    if bad == "corrupt":
        stage.path.write_bytes(b"torn!")
    elif bad == "missing":
        stage.path.unlink()
    elif bad == "capacity":
        stage.args[-1] = str(2**60)
    elif bad == "archive":
        stage.image.layer.unlink()
    elif bad == "driver-code":
        (stage.repo / "scripts/dev/build_capability_image.py").write_text("raise AssertionError('untrusted')")
    elif bad == "wheel-code":
        (stage.repo / "scripts/dev/wheel_inputs.py").write_text("raise AssertionError('untrusted')")
    r = cli(stage, monkeypatch, capsys, *stage.args, "--role", "worker-data", expected=1)
    assert not r["package_payloads_checked"] and not r["staged"] and not r["built"]
    assert not stage.dest.exists() or not list(stage.dest.iterdir())
    role = r["roles"]["worker-data"]
    if bad == "archive":
        assert role["blockers"] == ["archive-invalid:PYTHON_IMAGE"]
    else:
        assert role["blockers"] == ["staging-failed"]
        detail = role["staging_error"]
        assert {"corrupt": "pinned bytes", "capacity": "space", "missing": "catalog blob",
                "driver-code": "builder", "wheel-code": "builder"}[bad] in detail


def test_batch_rejects_indirect_or_incomplete_stage_paths(stage, capsys, monkeypatch):
    alias = stage.repo.parent / "alias"
    alias.symlink_to(stage.repo, target_is_directory=True)
    for options in [stage.args[:-2], ["--min-free-bytes", "1"], stage.args[:-1] + ["-1"],
                    ["--stage-directory", str(alias / "new"), "--min-free-bytes", "1"]]:
        with pytest.raises(SystemExit, match="2"):
            cli(stage, monkeypatch, capsys, *options)
    assert not stage.dest.exists() and not (stage.repo / "new").exists()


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
