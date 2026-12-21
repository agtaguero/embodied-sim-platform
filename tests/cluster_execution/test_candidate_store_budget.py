"""Store-wide accounting uses synthetic Docker save streams and an isolated local filesystem."""

from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from scripts.dev import check_candidate_store as audit, local_image_store as store
from . import test_local_image_store as sealed


image = sealed.image
LIMITS = dict(max_layouts=2, max_role_layouts=2, max_unique_bytes=2**20, max_role_unique_bytes=2**20)


def seal(image, limits=LIMITS, *, reserve=0):
    return store.seal(image.root, image.receipt, 2**20, reserve, limits=limits)


def version(image):
    raw = json.loads(image.objects.pop(image.receipt["local_id"]))
    raw["config"]["Labels"]["trial"] = "two"
    cfg = store.encode(raw)
    image.receipt.update(local_id=sealed.checksum(cfg), local_tag=image.receipt["local_tag"][:-12] + "c" * 12)
    image.objects[image.receipt["local_id"]] = cfg


def files(root):
    return {p.relative_to(root): (p.stat().st_ino, p.stat().st_nlink, p.stat().st_ctime_ns, p.read_bytes())
            for p in root.rglob("*") if p.is_file() and not p.is_symlink()}


def test_projection_counts_entire_batch_and_keeps_existing_layout_readable(image):
    first = seal(image)
    before = files(image.root)
    config = image.receipt["local_id"]
    limits = {**LIMITS, "max_layouts": 1, "max_role_layouts": 1}
    result = store.inventory(image.root, limits, targets={"web": config})
    assert not result["blockers"]
    assert result["batch"]["possible_reuse"] == ["web"]
    assert result["batch"]["minimum_new_layouts"] == 0
    assert not result["batch"]["manifest_reuse_verified"]
    assert not result["batch"]["additional_bytes_verified"]

    # A manifest or layer in the same role cannot substitute for a config ID.
    for other in [first["manifest_digest"], next(k for k in image.objects if k != config)]:
        result = store.inventory(image.root, limits, targets={"web": other})
        assert result["batch"]["missing_roles"] == ["web"]
        assert set(result["blockers"]) == {"max_layouts", "max_role_layouts/web"}

    assert not store.inventory(image.root, LIMITS, targets={"control": config})["blockers"]
    # Same config in another role still needs a new layout. Two roles require two slots.
    result = store.inventory(image.root, LIMITS, targets={"web": config, "control": config, "worker-data": config})
    assert result["batch"]["missing_roles"] == ["control", "worker-data"]
    assert result["batch"]["minimum_total_layouts"] == 3
    assert result["blockers"] == ["max_layouts"]
    assert len(image.calls) == 1 and files(image.root) == before


def test_whole_store_reuses_layout_and_counts_each_role_separately(image, monkeypatch):
    root = image.root
    assert store.inventory(root)["unique_bytes"] == 0 and not list(root.iterdir())
    first = seal(image)
    snapshot = files(root)
    report = store.inventory(root)
    size = sum(path.stat().st_size for path in (root / "blobs/sha256").glob("*/*"))
    assert size == report["unique_bytes"] and report["unique_objects"] == 4
    assert report["layouts"] == 1 and not report["blockers"]
    assert seal(image, dict.fromkeys(LIMITS, 0)) == first and files(root) == snapshot
    image.receipt.update(role="control", local_tag=image.receipt["local_tag"].replace("/web:", "/control:"))
    with pytest.raises(ValueError, match="max_layouts"):
        seal(image, {**LIMITS, "max_layouts": 1})
    assert files(root) == snapshot and len(image.calls) == 2
    assert seal(image, dict(max_unique_bytes=size, max_layouts=2, max_role_unique_bytes=size,
                            max_role_layouts=1))["manifest_digest"] == first["manifest_digest"]
    monkeypatch.setattr(store, "digest_file", lambda *_: pytest.fail("No bulk hashing during a count"))
    monkeypatch.setattr(store.offline_oci, "verify_layer", lambda *_: pytest.fail("No layer reads during a count"))
    report = store.inventory(root)
    assert report["layouts"] == 2 and report["unique_objects"] == 4 and report["unique_bytes"] == size
    assert report["roles"] == {r: dict(layouts=1, unique_objects=4, unique_bytes=size) for r in ("web", "control")}
    assert report["manifests"] == {r: [first["manifest_digest"]] for r in ("web", "control")}
    assert not report["layer_digests_checked"] and not report["external_references_checked"]


@pytest.mark.parametrize("key", sorted(LIMITS))
def test_only_new_manifest_and_config_cost_bytes_and_failed_admission_writes_nothing(image, key):
    original = seal(image)
    old = store.inventory(image.root)
    source = store.StoredImage(image.root, original)
    version(image)
    manifest = json.loads(source.raw)
    new_config = image.receipt["local_id"]
    size = len(image.objects[new_config])
    manifest["config"].update(size=size, digest=new_config)
    projected = old["unique_bytes"] + size + len(store.encode(manifest))
    allowed = dict(max_unique_bytes=projected, max_layouts=2, max_role_unique_bytes=projected, max_role_layouts=2)
    before = files(image.root)
    with pytest.raises(ValueError, match=key):
        seal(image, {**allowed, key: allowed[key] - 1})
    assert files(image.root) == before
    if key.endswith("layouts"):
        assert len(image.calls) == 1
    assert seal(image, allowed)["manifest_digest"] != original["manifest_digest"]
    report = store.inventory(image.root, allowed)
    assert not report["blockers"] and report["layouts"] == 2
    assert report["unique_bytes"] == projected and report["unique_objects"] == 6
    assert source.verify(2**20)["diff_ids_checked"]


def test_repository_lock_prevents_a_second_writer_and_partial_reads(image, monkeypatch):
    original = store._convert

    def convert(*args):
        with pytest.raises(ValueError, match="busy"):
            seal(image)
        with pytest.raises(ValueError, match="busy"):
            store.inventory(image.root)
        return original(*args)

    monkeypatch.setattr(store, "_convert", convert)
    seal(image)
    with store.budget.locked(image.root):
        assert store.inventory(image.root)["layouts"] == 1
        with pytest.raises(ValueError, match="busy"):
            seal(image)
    assert len(image.calls) == 1


@pytest.mark.parametrize("change", ["orphan", "temp", "extra", "missing", "detached", "indirect", "bad-index"])
def test_orphans_and_unfinished_exports_are_retained_and_block_growth(image, change):
    result = seal(image)
    root = image.root
    target = root / "manifests/web" / result["manifest_digest"][7:]
    local = target / "blobs/sha256" / result["local_id"][7:]
    if change == "orphan":
        digest = sha256(b"spare").hexdigest()
        spare = root / "blobs/sha256" / digest[:2] / digest
        spare.parent.mkdir(exist_ok=True)
        spare.write_bytes(b"spare")
    elif change == "temp":
        (root / ".seal-abandoned").mkdir()
    elif change == "extra":
        (target / "unlisted").write_bytes(b"spare")
    elif change == "indirect":
        (root / "manifests/other").symlink_to(root.parent, target_is_directory=True)
    elif change == "bad-index":
        (target / "index.json").write_bytes(b"{")
    else:
        copy = root.parent / "original"
        local.rename(copy)
        if change == "detached":
            local.write_bytes(copy.read_bytes())
    before = files(root)
    report = store.inventory(root)
    if change == "orphan":
        assert report["orphan_objects"] == [digest] and report["orphan_bytes"] == 5
        assert report["unique_bytes"] == report["roles"]["web"]["unique_bytes"] + 5
    else:
        assert report["incomplete"]
    version(image)
    with pytest.raises(ValueError, match="inventory"):
        seal(image)
    assert files(root) == before and len(image.calls) == 1 and not report["deleted"]


def test_interrupted_first_export_is_reported_without_initializing_or_following_debris(image):
    interrupted = image.root / ".seal-pending"
    interrupted.mkdir()
    (interrupted / "unfinished").write_bytes(b"preserve")
    before = files(image.root)
    report = store.inventory(image.root)
    assert not report["initialized"] and report["incomplete"] == [interrupted.name]
    assert report["blockers"] == ["incomplete-store"]
    with pytest.raises(ValueError, match="dedicated"):
        seal(image)
    assert not image.calls and files(image.root) == before


@pytest.mark.parametrize("previous", [False, True])
@pytest.mark.parametrize("stage", ["link", "rename"])
def test_failed_publication_retracts_only_new_unpublished_links_and_can_retry(image, monkeypatch, previous, stage):
    old = seal(image) if previous else None
    if old:
        version(image)
    before = store.inventory(image.root)
    rename, link = Path.rename, store.os.link
    linked = []

    def fail_link(path, target, *args, **kwargs):
        if target.parent.parent == image.root / "blobs/sha256":
            if linked:
                raise OSError("simulated disk full")
            linked.append(target)
        return link(path, target, *args, **kwargs)

    def fail_rename(path, target):
        if path.name == "layout":
            raise OSError("simulated disk full")
        return rename(path, target)

    with monkeypatch.context() as patch:
        if stage == "link":
            patch.setattr(store.os, "link", fail_link)
        else:
            patch.setattr(Path, "rename", fail_rename)
        with pytest.raises(OSError, match="simulated disk full"):
            seal(image)
    report = store.inventory(image.root)
    assert not report["blockers"]
    for field in ("layouts", "unique_objects", "unique_bytes", "manifests"):
        assert report[field] == before[field]
    if old:
        assert store.StoredImage(image.root, old).verify(2**20)["layer_digests_checked"]
    retry = seal(image)
    assert store.inventory(image.root)["layouts"] == int(previous) + 1
    assert store.StoredImage(image.root, retry).verify(2**20)["layer_digests_checked"]


@pytest.mark.parametrize("fault", ["acquired", "replaced", "published", "changed"])
def test_rebound_or_visible_objects_survive_an_interrupted_publish(image, monkeypatch, tmp_path, fault):
    old = seal(image)
    version(image)
    key = image.receipt["local_id"][7:]
    shared = image.root / "blobs/sha256" / key[:2] / key
    rename = Path.rename

    def stop(path, target):
        assert path.name == "layout" and shared.is_file()
        if fault == "acquired":
            store.os.link(shared, tmp_path / "external")
        elif fault == "replaced":
            shared.unlink()
            shared.write_bytes(b"preserve")
        elif fault == "changed":
            shared.write_bytes(b"preserve")
        else:
            rename(path, target)
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", stop)
        with pytest.raises(OSError, match="interrupted"):
            seal(image)
    report = store.inventory(image.root)
    assert store.StoredImage(image.root, old).verify(2**20)["layer_digests_checked"]
    if fault == "published":
        assert not report["blockers"] and report["layouts"] == 2
        assert store.StoredImage(image.root, seal(image)).verify(2**20)["layer_digests_checked"]
    else:
        assert report["layouts"] == 1 and report["orphan_objects"] == [key]
        assert report["blockers"] == ["unreferenced-objects"]
        if fault == "acquired":
            assert shared.samefile(tmp_path / "external")
        else:
            assert shared.read_bytes() == b"preserve"
        with pytest.raises(ValueError, match="inventory"):
            seal(image)


@pytest.mark.parametrize("variant", ["", None, False])
def test_config_rejected_by_the_oci_reader_cannot_enter_the_store(image, variant):
    cfg = json.loads(image.objects.pop(image.receipt["local_id"]))
    raw = store.encode(dict(cfg, variant=variant))
    image.receipt.update(local_id=sealed.checksum(raw))
    image.objects[image.receipt["local_id"]] = raw
    with pytest.raises(ValueError, match="platform"):
        seal(image)
    assert not list(image.root.iterdir())


@pytest.mark.parametrize("fault", ["concurrent", "reserve"])
def test_publication_rechecks_the_store_and_physical_reserve_after_export(image, monkeypatch, fault):
    original = store._convert

    def change(*args):
        result = original(*args)
        if fault == "concurrent":
            (image.root / "unexpected").write_bytes(b"keep")
        else:
            monkeypatch.setattr(store.shutil, "disk_usage", lambda *_: SimpleNamespace(free=9))
        return result

    monkeypatch.setattr(store, "_convert", change)
    with pytest.raises(ValueError, match="changed during export|storage reserve"):
        seal(image, reserve=10)
    assert not (image.root / "blobs").exists()
    if fault == "concurrent":
        assert (image.root / "unexpected").read_bytes() == b"keep"


def test_inventory_cli_and_pinned_limits_apply_before_writing_a_receipt(image, tmp_path, monkeypatch, capsys):
    src, dest, limits = (tmp_path / name for name in ("source", "receipt", "limits"))
    src.write_bytes(store.encode(image.receipt))
    limits.write_bytes(store.encode({**LIMITS, "max_layouts": 0}))
    args = ["--store", str(image.root), "--limits", str(limits), sha256(limits.read_bytes()).hexdigest()]
    monkeypatch.setattr(sys, "argv", ["store", *args, "--receipt", str(src), "--receipt-sha256",
                                     sha256(src.read_bytes()).hexdigest(), "--max-tar-bytes", str(2**20),
                                     "--min-free-bytes", "0", "--output", str(dest)])
    with pytest.raises(SystemExit, match="2"):
        store.main()
    assert not image.calls and not dest.exists() and "max_layouts" in capsys.readouterr().err
    assert not store.inventory(image.root)["initialized"] and not list(image.root.iterdir())
    seal(image)
    assert audit.main(["--inventory", *args]) == 1
    info = json.loads(capsys.readouterr().out)
    assert info["limits_sha256"] == args[-1] and info["blockers"] == ["max_layouts"]
    assert audit.main(["--inventory", *args[:2]]) == 0
    limits.write_bytes(b"{}")
    with pytest.raises(SystemExit, match="2"):
        audit.main(["--inventory", *args])


@pytest.mark.parametrize("fault", ["extra", "float", "bool", "negative", "missing", "duplicate", "symlink"])
def test_store_limits_are_strict_and_pinned(tmp_path, fault):
    path = tmp_path / "limits"
    data = LIMITS.copy()
    if fault == "extra":
        data["unknown"] = 0
    elif fault == "missing":
        del data["max_layouts"]
    elif fault in {"bool", "float", "negative"}:
        data["max_layouts"] = {"bool": False, "float": 2.0, "negative": -1}[fault]
    raw = store.encode(data)
    if fault == "duplicate":
        raw = b'{"max_layouts":1,' + raw[1:]
    path.write_bytes(raw)
    if fault == "symlink":
        link = tmp_path / "link"
        link.symlink_to(path)
        path = link
    with pytest.raises(ValueError):
        store.budget.read_limits((path, sha256(raw).hexdigest()))
