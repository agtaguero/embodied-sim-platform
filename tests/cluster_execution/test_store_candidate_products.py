"""The product batch is a byte archive. Restore separate raw files before a reviewed role build."""

from argparse import Namespace
from hashlib import sha256
import json

import pytest

from scripts.dev import store_candidate_products as products


def identity(data):
    return dict(sha256=sha256(data).hexdigest(), bytes=len(data))


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "library"
    (root / "manifests").mkdir(parents=True)
    data = b"example double build"
    source = tmp_path / "raw"
    source.write_bytes(data)
    row = identity(data)
    # Independent first and repeat runs may produce identical bytes.
    items = {"libero/" + run + "/model.whl": row for run in ("first", "repeat", "proposal")}
    items["openpi/model.whl"] = row
    return root, dict(schema=products.SCHEMA, files=items, source_commit="b" * 40,
                      release_eligible=False), {row["sha256"]: source}


def save(library):
    root, doc, sources = library
    preview = products.seal(root, doc, sources, 1)
    assert not preview["sealed"] and preview["files"] == 4 and preview["objects"] == 1
    assert not list((root / "manifests").iterdir())
    report = products.seal(root, doc, sources, 1, preview["append_bytes"])
    assert report["new_blob_bytes"] == preview["append_bytes"]
    return root / report["index"], report["index_sha256"]


def test_archive_is_idempotent_and_restores_independent_run_files(library, tmp_path):
    root, doc, sources = library
    index, digest = save(library)
    pin, = sources
    assert json.loads(index.read_bytes()) == doc
    assert not products.blob(root, pin).samefile(sources[pin])
    assert products.seal(root, doc, sources, 0, 0)["new_blob_bytes"] == 0
    destination = tmp_path / "readback"
    report = products.restore(index, digest, destination, 1)
    assert report["files"] == 4 and report["release_eligible"] is False
    original = sources[pin].read_bytes()
    outputs = [destination / name for name in doc["files"]]
    assert all(p.read_bytes() == original and p.stat().st_nlink == 1 for p in outputs)
    outputs[0].write_bytes(b"test change")
    assert products.blob(root, pin).read_bytes() == original == outputs[1].read_bytes()
    with pytest.raises(ValueError, match="fresh"):
        products.restore(index, digest, destination, 1)
    assert outputs[0].read_bytes() == b"test change"


@pytest.mark.parametrize("roles,count", [(["bench-libero"], 3), (["policy-openpi"], 1),
                                         (["policy-openpi", "bench-libero"], 4)])
def test_role_selection_uses_only_its_original_directory(library, tmp_path, roles, count):
    receipt = save(library)
    destination = tmp_path / "selected"
    result = products.restore(*receipt, destination, 0, roles)
    assert result["files"] == count == len(list(destination.rglob("*.whl")))
    assert (destination / "libero").exists() == ("bench-libero" in roles)
    with pytest.raises(ValueError, match="requested role"):
        products.restore(*receipt, tmp_path / "insufficient", 0, ["policy-openpi-robocasa"])


@pytest.mark.parametrize("name", ["../escape.json", "/libero/wheel.whl", "libero/../other.whl", "libero\\sub/x.json",
                                  "libero/toomany/levels/name.txt", "unrelated/data.json", "octo/name.sh",
                                  "sdists/not-a-run/wheel.whl", "openpi/first/wheel.whl", "libero/é.whl"])
def test_only_original_group_names_and_bounded_paths(library, name):
    root, doc, sources = library
    doc["files"][name] = next(iter(doc["files"].values()))
    with pytest.raises(ValueError, match="path"):
        products.seal(root, doc, sources, 0, 0)


@pytest.mark.parametrize("fault", ["reserve", "budget", "aliased", "changed", "invalid_bytes", "volume"])
def test_incomplete_inputs_never_publish_the_index(library, tmp_path, fault, monkeypatch):
    root, doc, sources = library
    pin, = sources
    path = sources[pin]
    size = path.stat().st_size
    if fault == "aliased":
        sources[pin] = tmp_path / "alias"
        sources[pin].symlink_to(path)
    if fault == "changed":
        path.write_bytes(b"x" * size)
    if fault == "invalid_bytes":
        doc["files"]["openpi/model.whl"] = dict(bytes=True, sha256=pin)
    if fault == "volume":
        monkeypatch.setattr(products, "MAX_TOTAL", size - 1)
    with pytest.raises(ValueError):
        products.seal(root, doc, sources, 2**63 if fault == "reserve" else 0, size + int(fault == "budget"))
    assert not list((root / "manifests").iterdir())
    assert not products.blob(root, pin).exists()


@pytest.mark.parametrize("fault", ["index", "changed", "alias", "absent", "reserve", "library", "release"])
def test_invalid_archive_is_rejected_before_exposing_output(library, tmp_path, fault):
    root, doc, sources = library
    if fault == "release":
        doc["release_eligible"] = True
    index, pin = save(library)
    item, = sources
    obj = products.blob(root, item)
    if fault == "index":
        pin = "0" * 64
    if fault == "changed":
        obj.write_bytes(b"x" * obj.stat().st_size)
        with pytest.raises(ValueError):
            products.seal(root, doc, sources, 0, 0)
    if fault in {"alias", "absent"}:
        obj.rename(tmp_path / "moved")
        if fault == "alias":
            obj.symlink_to(sources[item])
    dest = (root if fault == "library" else tmp_path) / "restored"
    with pytest.raises(ValueError):
        products.restore(index, pin, dest, 2**63 if fault == "reserve" else 0)
    assert not dest.exists()


def test_receipt_digest_cannot_be_replaced_with_another_build(tmp_path):
    (tmp_path / "proposal").mkdir()
    target = tmp_path / "proposal/review.json"
    target.write_text("{}")
    with pytest.raises(ValueError, match="Receipt changed"):
        products.collect(None, Namespace(libero=(str(tmp_path), "0" * 64)))
    target.write_text(json.dumps(dict(schema="wrong")))
    with pytest.raises(ValueError, match="receipt"):
        products.collect(None, Namespace(libero=(str(tmp_path), sha256(target.read_bytes()).hexdigest())))
