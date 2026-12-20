"""Review local archives without considering a Docker tag a verified backup."""

from dataclasses import replace
from hashlib import sha256
import json

import pytest

from scripts.dev import check_candidate_store as audit
from . import test_local_image_store as sealed


image = sealed.image


def write(path, receipt):
    raw = sealed.store.encode(receipt)
    path.write_bytes(raw)
    return path, sha256(raw).hexdigest()


@pytest.fixture
def group(image, monkeypatch, tmp_path):
    first = sealed.seal(image)
    other = dict(first, role="control", local_tag=first["local_tag"].replace("/web:", "/control:"),
                 dockerfile="config/kubernetes/images/Dockerfile.platform")
    # Distinct consumers of the same synthetic OCI image on the same filesystem.
    fixture = {**image.catalog, "control": {"dockerfile": other["dockerfile"]}}
    base = image.root / "manifests"
    old = base / "web" / first["manifest_digest"][7:]
    second = base / "control" / old.name
    (second / "blobs/sha256").mkdir(parents=True)
    for file in old.rglob("*"):
        if file.is_file():
            (second / file.relative_to(old)).hardlink_to(file)
    monkeypatch.setattr(audit, "_catalog", lambda commit: fixture)
    monkeypatch.setattr(audit.inventory, "snapshot", lambda: pytest.fail("Unexpected Docker access"))
    image.receipts = [write(tmp_path / (item["role"] + ".json"), item) for item in (first, other)]
    image.first, image.other = first, other
    image.items = sealed.store.StoredImage(image.root, first).image
    image.limit = sum(len(image.objects[key]) for key in image.layers)
    return image


def test_metadata_does_not_hash_payloads_and_full_review_charges_every_reference(group, monkeypatch):
    checked = []
    verify = audit.store.offline_oci.verify_layer

    def count(path, digest, diff_id, remaining):
        checked.append((digest, diff_id, remaining))
        return verify(path, digest, diff_id, remaining)

    monkeypatch.setattr(audit.store.offline_oci, "verify_layer", count)
    meta = audit.review(group.root, group.receipts)
    assert len(meta["images"]) == 2 and meta["unique_layers"] == 2 and meta["layer_references"] == 6
    assert meta["unique_compressed_bytes"] < meta["referenced_compressed_bytes"]
    assert not meta["diff_ids_checked"] and meta["unique_expanded_bytes"] is None
    assert meta["docker"] is None and not checked
    full = audit.review(group.root, group.receipts, limit=group.limit)
    assert full["layer_digests_checked"] and full["diff_ids_checked"]
    assert len(checked) == 2 and len({x[0] for x in checked}) == 2
    assert full["unique_expanded_bytes"] == sum(len(group.objects[k]) for k in set(group.layers))
    assert all(v["expanded_bytes"] == group.limit for v in full["images"].values())
    assert not any(full[k] for k in ("deployed", "loaded", "deleted"))
    with pytest.raises(ValueError, match="budget"):
        audit.review(group.root, group.receipts, limit=group.limit - 1)


@pytest.mark.parametrize("fault", ["duplicate", "changed", "missing", "empty", "zero", "negative", "bool", "recipe",
                                   "config", "test", "linked", "detached", "digest"])
def test_no_proof_for_incomplete_receipts_or_indirect_objects(group, fault):
    limit = group.limit
    rows = group.receipts
    if fault == "duplicate":
        rows.append(rows[0])
    elif fault == "empty":
        rows.clear()
    elif fault in {"negative", "bool", "zero"}:
        limit = {"negative": -1, "bool": True, "zero": 0}[fault]
    elif fault in {"linked", "detached", "missing"}:
        member, _ = group.items.layers[0]
        data = member.read_bytes()
        original = member.with_suffix(".saved")
        member.rename(original)
        if fault == "linked":
            member.symlink_to(original)
        elif fault == "detached":
            member.write_bytes(data)
    elif fault == "digest":
        rows[0] = (rows[0][0], "0" * 64)
    elif fault == "changed":
        rows[0][0].write_bytes(b"changed")
    else:
        change = {"config": {"local_id": "sha256:" + "f" * 64}, "recipe": {"dockerfile_sha256": "f" * 64},
                  "test": {"build_check": {}}}[fault]
        rows[0] = write(rows[0][0], {**group.first, **change})
    with pytest.raises((ValueError, OSError)):
        audit.review(group.root, rows, limit=limit)


def test_no_stat_only_reuse_across_audits_and_no_repair(group):
    audit.review(group.root, group.receipts, limit=group.limit)
    path, _ = group.items.layers[0]
    altered = b"x" * path.stat().st_size
    path.write_bytes(altered)
    assert not audit.review(group.root, group.receipts)["layer_digests_checked"]
    with pytest.raises(ValueError, match="gzip|digest"):
        audit.review(group.root, group.receipts, limit=group.limit)
    assert path.read_bytes() == altered


def test_changed_alias_while_scanning_other_layers_stops_review(group, monkeypatch):
    original = audit.store.offline_oci.verify_layer

    def swap(path, *args):
        result = original(path, *args)
        if path.name == group.items.layers[1][1]:
            row = group.receipts[0][0]
            row.write_bytes(row.read_bytes() + b" ")
        return result

    monkeypatch.setattr(audit.store.offline_oci, "verify_layer", swap)
    with pytest.raises(ValueError, match="changed"):
        audit.review(group.root, group.receipts, limit=group.limit)


def test_do_not_combine_matching_bytes_with_contradictory_diff_ids(group, monkeypatch):
    original = audit.store.StoredImage

    def drift(root, receipt):
        obj = original(root, receipt)
        if receipt["role"] == "control":
            obj.image = replace(obj.image, diff_ids=("sha256:" + "9" * 64, *obj.image.diff_ids[1:]))
        return obj

    monkeypatch.setattr(audit.store, "StoredImage", drift)
    with pytest.raises(ValueError, match="conflicting diff"):
        audit.review(group.root, group.receipts, limit=group.limit)


def test_docker_coverage_keeps_unsealed_builds_tests_and_other_aliases_separate(group, monkeypatch, capsys):
    ident = group.first["local_id"]
    tag = group.first["local_tag"]
    check = tag.replace(":build-", ":check-fixture-warm-")
    pending = tag.replace("/web:", "/worker-data:")
    objects = {ident: dict(tags=[tag, check], expected_metadata=True, revision=group.first["source_commit"],
                           container=True, other_aliases=1)}
    monkeypatch.setattr(audit.inventory, "snapshot", lambda: {"objects": objects})
    args = ["--store", str(group.root), "--check-docker"]
    for path, digest in group.receipts:
        args += ["--receipt", str(path), digest]
    assert audit.main(args) == 0
    result = json.loads(capsys.readouterr().out)["docker"]
    assert result["matched"] == [tag] and result["checks"] == [check]
    assert result["archive_only"] == [group.other["local_tag"]]
    assert result["local_references"] == [ident] and not result["external_references_checked"]
    objects[ident]["tags"].append(pending)
    assert audit.main(args) == 1
    assert json.loads(capsys.readouterr().out)["docker"]["unsealed"] == [pending]
    objects[ident]["expected_metadata"] = False
    assert audit.main(args) == 1
    result = json.loads(capsys.readouterr().out)["docker"]
    assert result["conflict"] == [tag] and not result["checks"]


def test_concurrent_docker_edit_is_not_a_consistent_snapshot(group, monkeypatch):
    snapshots = iter([{"objects": {}}, {"objects": {"new": {}}}])
    monkeypatch.setattr(audit.inventory, "snapshot", lambda: next(snapshots))
    with pytest.raises(ValueError, match="inventory changed"):
        audit.review(group.root, group.receipts, check_docker=True)
