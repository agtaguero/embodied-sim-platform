"""Use small synthetic archives only. Never require Kit, a driver or a host runtime."""

from hashlib import sha256
import json

import pytest

from scripts.dev import robodojo_kit_store as store
from . import test_prepare_robodojo_kit as original


releases = original.releases


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "library"
    (root / "blobs/sha256").mkdir(parents=True)
    (root / "manifests").mkdir()
    return root


def test_intake_and_recovery_share_only_the_six_lock_members(library, releases, tmp_path, capsys):
    folder, lock, _ = releases
    expected = {r[key]["filename"] for r in lock["extensions"].values() for key in ("index", "registry", "archive")}
    (folder / "unrelated").write_bytes(b"never store")
    old = {p.name: p.read_bytes() for p in folder.iterdir()}
    args = ["--store", str(library)]
    store.main([*args, "--inputs", str(folder), "--min-free-bytes", "0"])
    review = json.loads(capsys.readouterr().out)
    assert review["catalog_created"] and review["input_bytes"] == review["new_blob_bytes"] == sum(
        len(old[name]) for name in expected)
    assert not review["simulator_started"] and not review["output_created"] and not review["release_eligible"]
    manifest = library / "manifests" / review["batch"] / "catalog.json"
    doc = json.loads(manifest.read_bytes())
    assert set(doc["items"]) == expected and len(doc["objects"]) == 6
    assert str(tmp_path) not in manifest.read_text()
    for name in expected:
        key = sha256(old[name]).hexdigest()
        blob = library / doc["objects"][key]["path"]
        assert blob.read_bytes() == old[name] and not blob.samefile(folder / name)
    before = {p.name: p.stat().st_ino for p in library.rglob("*") if p.is_file()}
    again = store.review(library, inputs=folder, reserve=0)
    assert not again["catalog_created"] and again["new_blob_bytes"] == 0
    assert before == {p.name: p.stat().st_ino for p in library.rglob("*") if p.is_file()}
    assert old == {p.name: p.read_bytes() for p in folder.iterdir()}
    folder.rename(tmp_path / "detached")
    target = tmp_path / "3"
    assert store.review(library, output=target)["output_created"]
    restored = store.review(library, verify=target)
    assert restored["catalog_sha256"] == review["catalog_sha256"] and restored["directory_checked"]
    assert restored["extensions"] == review["extensions"]
    with pytest.raises(FileExistsError):
        store.review(library, output=target)


@pytest.mark.parametrize("fault", ["size", "hash", "link", "aliased", "reserve", "missing", "unsafe", "mixed"])
def test_intake_stops_before_exposing_a_batch(library, releases, fault):
    folder, _, _ = releases
    item = folder / "sdk-registry.gz"
    if fault == "size":
        item.write_bytes(b"x")
    elif fault == "hash":
        item.write_bytes(b"x" * item.stat().st_size)
    elif fault == "missing":
        item.unlink()
    elif fault == "link":
        item.rename(folder / "other")
        item.symlink_to(folder / "other")
    elif fault == "aliased":
        (folder / "other").hardlink_to(item)
    elif fault == "unsafe":
        data = json.loads(store.kit.LOCK.read_bytes())
        data["extensions"][store.kit.URDF]["archive"]["filename"] = "../outside.zip"
        store.kit.LOCK.write_text(json.dumps(data))
    with pytest.raises((OSError, ValueError)):
        store.review(library, inputs=folder, reserve=2**60 if fault == "reserve" else 0,
                     output=library.parent / "extensions" if fault == "mixed" else None)
    assert not any(p.is_file() for p in library.rglob("*"))


@pytest.mark.parametrize("failure", ["catalog", "alias", "blob", "output"])
def test_readback_requires_the_exact_batch_and_all_original_bytes(library, releases, failure):
    report = store.review(library, inputs=releases[0], reserve=0)
    path = library / "manifests" / report["batch"] / "catalog.json"
    if failure == "catalog":
        path.write_bytes(path.read_bytes() + b" ")
    elif failure == "alias":
        other = path.rename(path.with_name("other"))
        path.symlink_to(other)
    elif failure == "blob":
        blob = next((library / "blobs/sha256").glob("*/*"))
        blob.write_bytes(b"!" * blob.stat().st_size)
    dest = library / "invalid" if failure == "output" else library.parent / "unexpected"
    with pytest.raises(ValueError):
        store.review(library, output=dest)
    assert not dest.exists()


def test_interrupted_intake_has_no_receipt_and_reuses_verified_objects(library, releases, monkeypatch):
    publish = store.ingest.publish
    calls = []

    def interrupted(staged, target, checksum):
        if len(calls) == 3:
            raise OSError("out of space")
        calls.append(target)
        return publish(staged, target, checksum)

    with monkeypatch.context() as patch:
        patch.setattr(store.ingest, "publish", interrupted)
        with pytest.raises(OSError, match="out of space"):
            store.review(library, inputs=releases[0], reserve=0)
    assert len(calls) == 3 and not list((library / "manifests").iterdir())
    original = sum(p.stat().st_size for p in calls)
    report = store.review(library, inputs=releases[0], reserve=0)
    assert report["new_blob_bytes"] == report["input_bytes"] - original and report["catalog_created"]
    assert store.review(library)["extensions"] == report["extensions"]
