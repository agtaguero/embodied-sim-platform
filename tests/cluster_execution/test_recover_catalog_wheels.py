"""Reuse only locked bytes from a previous view of the same material library."""

from hashlib import sha256
import json

import pytest

from scripts.dev import recover_catalog_wheels as recover
from scripts.dev.image_materials import MaterialCatalog
from tests.cluster_execution import test_ingest_image_materials as fixtures

batch = fixtures.batch
LOCK = "config/requirements/local.lock.txt"


def archive(base, data, name=fixtures.WHEEL, **extra):
    root = base.parents[2]
    path = root / "manifests/older/catalog.json"
    path.parent.mkdir()
    digest = sha256(data).hexdigest()
    obj = root / "blobs/sha256" / digest[:2] / digest
    obj.parent.mkdir(parents=True)
    obj.write_bytes(data)
    row = {"kind": "wheel", "state": "candidate", "blob_sha256": digest, "candidate_sha256": digest,
           "filename": name, "reason": "unknown to parent", **extra}
    record = {"schema": "sim-local.materials-catalog.v1", "batch": "older",
              "objects": {digest: {"path": obj.relative_to(root).as_posix(), "bytes": len(data)}},
              "items": {"wheel:sha256:" + digest: row}}
    path.write_text(json.dumps(record))
    return path, sha256(path.read_bytes()).hexdigest(), obj, digest


def test_registered_image_inputs_require_a_matching_python_and_committed_lock(batch):
    _, repo, _, base, pin, data, _ = batch
    old, previous, _, digest = archive(base, data)
    lock, source = recover.updates.WHEEL_INPUTS["policy-octo"]
    path = repo / lock
    path.parent.mkdir(parents=True)
    path.write_bytes((repo / LOCK).read_bytes())
    recover.build.git(repo, "add", "--", lock)
    recover.build.git(repo, "-c", "user.email=test@example.invalid", "-c", "user.name=fixture",
                      "commit", "-qm", "candidate")
    path.write_bytes(b"edited")
    args = repo, "HEAD", base, pin, old, previous
    preview = recover.recover(*args, lock, "3.10", [digest], 0)
    assert not preview["recorded"] and preview["reconciliation"]["lock"] == lock
    for name, python in [(lock, "3.11"), (source, "3.10"), (lock.replace("policy-", "other-"), "3.10")]:
        with pytest.raises(ValueError, match="target Python"):
            recover.recover(*args, name, python, [digest], 0)


def test_preview_and_retry_preserve_both_catalogs_and_do_not_copy_archives(batch):
    _, repo, _, base, pin, data, _ = batch
    old, previous, obj, digest = archive(base, data)
    inode, links = obj.stat().st_ino, obj.stat().st_nlink
    (repo / LOCK).write_text("not a committed lock")
    args = (repo, "HEAD", base, pin, old, previous, LOCK, "3.10", [digest], 0)
    before = recover.recover(*args)
    current = old.parent.parent / before["batch"] / "catalog.json"
    assert not current.exists() and not before["recorded"]
    receipt = recover.recover(*args, record=True)
    assert recover.recover(*args, record=True) == receipt == dict(before, recorded=True)
    assert receipt["new_blob_bytes"] == 0
    assert receipt["reconciliation"]["wheels"][digest]["requirement"] == "demo==1.0"
    assert not MaterialCatalog(base, pin, None).wheels and not MaterialCatalog(old, previous, None).wheels
    view = MaterialCatalog(current, receipt["catalog_sha256"], None)
    assert view.wheels == {fixtures.WHEEL: digest}
    assert view.blob(digest) == obj and (obj.stat().st_ino, obj.stat().st_nlink) == (inode, links)
    doc = json.loads(current.read_bytes())
    assert doc["roles"] == [] and doc["parent_sha256"] == pin
    assert doc["items"]["pending"] == json.loads(base.read_bytes())["items"]["pending"]
    assert doc["reconciliation"]["historical_sha256"] == previous
    assert "unknown to parent" not in current.read_text()
    current.rename(current.with_suffix(".saved"))
    current.write_bytes(b"collision")
    with pytest.raises(ValueError, match="existing catalog"):
        recover.recover(*args, record=True)
    assert current.read_bytes() == b"collision"


@pytest.mark.parametrize("fault", [
    "unlocked", "tag", "platform", "missing", "tampered", "linked", "wrong-name", "untrusted", "conflict",
    "reserve", "prior-pin", "parent-pin", "third-view", "lock-path", "extra-unknown", "duplicate", "occupied",
])
def test_failures_do_not_publish_a_reconciliation(batch, tmp_path, fault):
    _, repo, _, base, pin, data, other = batch
    if fault == "unlocked":
        data = fixtures.wheel_bytes(body=b"different")
    if fault in {"platform", "tag"}:
        data = other
    name = {"wrong-name": "other-1.0-py3-none-any.whl", "platform": "demo-1.0-cp310-cp310-win_amd64.whl"}.get(
        fault, fixtures.WHEEL
    )
    options = {"untrusted": {"state": "quarantined"}, "conflict": {"expected_sha256": "9" * 64}}.get(fault, {})
    old, previous, obj, digest = archive(base, data, name, **options)
    digests = [digest]
    if fault == "missing":
        obj.rename(obj.with_suffix(".other"))
    if fault == "tampered":
        obj.write_bytes(b"!" * len(data))
    if fault == "linked":
        obj.symlink_to(obj.rename(obj.with_suffix(".moved")))
    if fault == "third-view":
        relocated = tmp_path / "different/manifests/older/catalog.json"
        relocated.parent.mkdir(parents=True)
        old = old.rename(relocated)
    if fault == "occupied":
        value = json.loads(base.read_bytes())
        value["items"]["pending"]["filename"] = name
        base.write_text(json.dumps(value))
        pin = sha256(base.read_bytes()).hexdigest()
    if fault in {"extra-unknown", "duplicate"}:
        digests.append(digest if fault == "duplicate" else "f" * 64)
    with pytest.raises(ValueError):
        recover.recover(repo, "HEAD", base, "f" * 64 if fault == "parent-pin" else pin,
                        old, "f" * 64 if fault == "prior-pin" else previous,
                        "../" + LOCK if fault == "lock-path" else LOCK, "3.10", digests,
                        2**80 if fault == "reserve" else 0, record=True)
    assert not list(base.parent.parent.glob("recovered-*"))
