"""The standalone OpenPI builder intake must remain bound to Git as well as each transfer receipt."""

from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from scripts.dev import ingest_openpi_tools as intake
from .test_ingest_candidate_wheels import make_wheel, save, SOURCE


@pytest.fixture
def batch(tmp_path, monkeypatch):
    stage = tmp_path / "incoming"
    stage.mkdir(mode=0o700)
    manifest = tmp_path / "materials/manifests/base/catalog.json"
    manifest.parent.mkdir(parents=True)
    pin = save(manifest, dict(schema="sim-local.materials-catalog.v1", batch="base", items={}, objects={}))
    lock = json.loads(intake.openpi.TOOLS_LOCK.read_bytes())
    commit = "b" * 40

    def git(root, *args):
        if args[0] == "rev-parse":
            return commit.encode()
        assert args == ("cat-file", "blob", commit + ":" + intake.updates.OPENPI_BUILD_TOOLS)
        return json.dumps(lock).encode()

    monkeypatch.setattr(intake.updates, "git", git)

    def create(fault=""):
        filename = "packaging-1-py3-none-any.whl"
        data = make_wheel("packaging", fault or None)
        row = dict(filename=filename, sha256=sha256(data).hexdigest(), bytes=len(data), url=SOURCE + filename)
        item = next(r for r in lock["wheels"] if r["filename"].startswith("packaging-"))
        item.update(row)
        wheel = stage / filename
        wheel.write_bytes(data)
        approved = tmp_path / "tools.csv"
        roles = " ".join(intake.ROLES) + (" unexpected" if fault == "role" else "")
        approved.write_text("filename,sha256,bytes,url,roles\n" + f"{filename},{row['sha256']},{len(data)},{row['url']},{roles}\n")
        approval = sha256(approved.read_bytes()).hexdigest()
        save(stage / (filename + ".json"), dict(row, source_csv_sha256=approval, http=200, redirects=0))
        return SimpleNamespace(material_catalog=manifest, catalog_sha256=pin, approval=(approved, approval),
                               commit="HEAD", stage=stage, append_bytes=None, min_free_bytes=None,
                               wheel=wheel, item=item)

    return create


def test_review_then_add_and_verify_archived_receipts(batch):
    options = batch()
    review = intake.run(options)
    assert review["extension"] is None and review["append_bytes"] == options.wheel.stat().st_size
    assert not (options.material_catalog.parents[2] / "blobs").exists()
    options.append_bytes = review["append_bytes"]
    options.min_free_bytes = 0
    extension = intake.run(options)["extension"]
    assert extension["inputs"] == 1 and extension["parent_sha256"] == options.catalog_sha256
    options.wheel.unlink()
    options.material_catalog = options.material_catalog.parent.parent / extension["batch"] / "catalog.json"
    options.catalog_sha256 = extension["catalog_sha256"]
    options.append_bytes = 0
    repeat = intake.run(options)
    assert repeat["from_catalog"] == repeat["reused"] == 1 and repeat["extension"] is None


@pytest.mark.parametrize("fault", ["git", "bytes", "receipt", "capacity", "role", "target", "digest", "missing"])
def test_partial_or_changed_batch_cannot_publish(batch, fault):
    options = batch(fault)
    options.append_bytes = options.wheel.stat().st_size
    options.min_free_bytes = 0
    if fault == "git":
        options.item["sha256"] = "0" * 64
    elif fault == "bytes":
        options.append_bytes += 1
    elif fault == "receipt":
        options.wheel.with_suffix(".whl.json").write_bytes(b"{}")
    elif fault == "capacity":
        options.min_free_bytes = 2**62
    elif fault == "missing":
        options.wheel.unlink()
        options.wheel.with_suffix(".whl.json").unlink()
    with pytest.raises(ValueError):
        intake.run(options)
    assert not (options.material_catalog.parents[2] / "blobs").exists()
