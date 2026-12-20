"""Compare real captures and reject untrusted manifests before a workstation cutover review."""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import sqlite3
import sys

import pytest

from local_platform.migration.snapshot import capture, encoded
from scripts.dev import compare_migration_snapshots as report


def sample(tmp_path, name, text, paths):
    source = tmp_path / (name + "-source")
    vault = tmp_path / name
    source.mkdir()
    for path, data in paths.items():
        file = source / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    for db in ("platform.sqlite3", "execution-capacity.sqlite3"):
        with closing(sqlite3.connect(source / db)) as conn:
            conn.execute("CREATE TABLE entries(id INTEGER PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO entries VALUES (1, ?)", (text,))
            conn.commit()
    return vault, capture(source, vault, source_commit="1" * 40)


def seal(vault, body):
    data = {k: v for k, v in body.items() if k != "sha256"}
    digest = sha256(encoded(data)).hexdigest()
    vault.mkdir()
    (vault / "snapshot.json").write_bytes(encoded(dict(data, sha256=digest)))
    return digest


def cli(monkeypatch, capsys, before, left, after, right, *extra):
    monkeypatch.setattr(sys, "argv", ["compare", "--before", str(before), "--before-digest", left,
                                     "--after", str(after), "--after-digest", right, *extra])
    status = report.main()
    return status, json.loads(capsys.readouterr().out)


def test_compare_real_captures_counts_content_once_and_checks_table_hashes(tmp_path, monkeypatch, capsys):
    old, a = sample(tmp_path, "old", "before", {
        "runs/first": b"same", "runs/latest": b"old", "generation/plans/keep.json": b"{}",
    })
    new, b = sample(tmp_path, "new", "after", {
        "runs/alias": b"same", "runs/again": b"same", "runs/latest": b"new", "generation/plans/keep.json": b"{}",
    })
    status, result = cli(monkeypatch, capsys, old, a["sha256"], new, b["sha256"])
    assert status == 1
    assert not result["payloads_verified"] and not result["same_source_id"] and not result["same_snapshot"]
    assert result["before"]["rows"] == result["after"]["rows"] == 1
    assert result["tables"]["changed"] == ["runs.entries"]
    assert result["history"]["changed"] == ["capacity"]
    assert result["databases"]["changed"] == ["runs"]
    assert result["paths"] == {"added": 2, "removed": 1, "changed": 1}
    assert "runs/alias" not in json.dumps(result)
    assert result["added_objects"] == result["removed_objects"] == 1
    assert result["added_object_bytes"] == result["removed_object_bytes"] == 3
    assert result["after"]["object_bytes"] == 9 and result["after"]["objects"] == 3
    assert result["after"]["controller_bytes"] == 11 and result["after"]["paths"] == 4
    details = report.compare(old, a["sha256"], new, b["sha256"], include_paths=True)["path_details"]
    assert details == {"added": ["runs/again", "runs/alias"], "removed": ["runs/first"], "changed": ["runs/latest"]}


def test_only_manifests_are_required_and_identical_content_does_not_bind_different_sources(tmp_path, monkeypatch, capsys):
    _, body = sample(tmp_path, "captured", "unchanged", {"runs/trial": b"one"})
    before, after = tmp_path / "before", tmp_path / "after"
    digest = seal(before, body)
    status, result = cli(monkeypatch, capsys, before, digest, before, digest)
    assert status == 0 and result["same_source_id"] and result["same_snapshot"]
    assert not result["payloads_verified"]
    other = seal(after, dict(body, source_id="12345678-1234-1234-1234-123456789abc"))
    result = report.compare(before, digest, after, other)
    assert not result["same_source_id"] and not result["same_snapshot"] and not result["added_objects"]
    assert all(not values for values in result["tables"].values())


@pytest.fixture
def baseline(tmp_path):
    vault, body = sample(tmp_path, "sealed", "v1", {"runs/output": b"abc"})
    return vault, body


@pytest.mark.parametrize("damage", ["alias-size", "private", "duplicate", "boolean", "kind", "db", "history", "table"])
def test_resealed_invalid_inventory_is_rejected(baseline, tmp_path, damage):
    vault, body = baseline
    data = deepcopy(body)
    entry = data["files"][0]
    if damage == "alias-size":
        entry["bytes"] = 2
    elif damage == "private":
        entry["path"] = "runs/credential.json"
    elif damage == "duplicate":
        data["files"].append(entry)
    elif damage == "boolean":
        entry["bytes"] = True
    elif damage == "kind":
        entry["kind"] = "document"
    elif damage == "db":
        data["databases"]["runs"]["source"] = "elsewhere.sqlite3"
    elif damage == "history":
        data["history"]["capacity"]["snapshot"] = "other.jsonl"
    else:
        data["databases"]["runs"]["tables"]["entries"]["count"] = -1
    candidate = tmp_path / "candidate"
    digest = seal(candidate, data)
    with pytest.raises(ValueError):
        report.compare(vault, body["sha256"], candidate, digest)


def test_cli_never_accepts_a_stale_pin_an_indirect_manifest_or_a_modified_body(baseline, tmp_path, monkeypatch, capsys):
    vault, body = baseline
    digest = body["sha256"]
    with pytest.raises(SystemExit, match="2"):
        cli(monkeypatch, capsys, vault, digest, vault, "a" * 64)
    assert "independently recorded" in capsys.readouterr().err
    alias = tmp_path / "alias"
    alias.mkdir()
    (alias / "snapshot.json").symlink_to(vault / "snapshot.json")
    with pytest.raises(ValueError, match="ordinary"):
        report.compare(vault, digest, alias, digest)
    altered = tmp_path / "altered"
    altered.mkdir()
    (altered / "snapshot.json").write_bytes(encoded(dict(body, files=[])))
    with pytest.raises(ValueError, match="manifest digest"):
        report.compare(vault, digest, altered, digest)


def test_bidirectional_object_reuse_and_table_deletion_need_no_new_payload(baseline, tmp_path, monkeypatch, capsys):
    old, body = baseline
    other = tmp_path / "new"
    changed = deepcopy(body)
    changed["source_commit"] = "2" * 40
    changed["databases"] = {}
    changed["history"] = {}
    changed["files"][0].update(path="generation/plans/reuse.json", kind="document")
    new_digest = seal(other, changed)
    old_digest = body["sha256"]
    status, result = cli(monkeypatch, capsys, old, old_digest, other, new_digest, "--include-paths")
    assert status == 1
    assert result["same_source_id"] and not result["same_snapshot"]
    assert result["databases"]["removed"] == ["runs"]
    assert result["tables"]["removed"] == ["runs.entries"] and result["history"]["removed"] == ["capacity"]
    assert result["added_object_bytes"] == result["removed_object_bytes"] == 0
    assert result["path_details"]["added"] == ["generation/plans/reuse.json"]
    assert result["path_details"]["removed"] == ["runs/output"]
    assert result["after"]["controller_bytes"] == result["after"]["controller_unique_bytes"] == 0
    assert result["before"]["largest_object_bytes"] == result["after"]["largest_object_bytes"] == 3
    reverse = report.compare(other, new_digest, old, old_digest)
    assert reverse["tables"]["added"] == result["tables"]["removed"]


@pytest.mark.parametrize(("key", "value"), [
    ("source_id", "unknown"), ("source_commit", "HEAD"), ("sqlite_version", None), ("tool_version", ""),
])
def test_invalid_metadata_cannot_hide_behind_a_new_pin(baseline, tmp_path, key, value):
    old, body = baseline
    other = tmp_path / "changed"
    digest = seal(other, {**body, key: value})
    with pytest.raises(ValueError, match="Invalid snapshot"):
        report.compare(old, body["sha256"], other, digest)


def test_snapshot_protocol_requires_logical_digest_and_rejects_unregistered_documents(baseline, tmp_path):
    old, body = baseline
    pretty = tmp_path / "pretty"
    pretty.mkdir()
    (pretty / "snapshot.json").write_text(json.dumps(body, indent=2))
    raw_digest = sha256((pretty / "snapshot.json").read_bytes()).hexdigest()
    assert raw_digest != body["sha256"]
    with pytest.raises(ValueError, match="independently"):
        report.compare(old, body["sha256"], pretty, raw_digest)
    assert report.compare(old, body["sha256"], pretty, body["sha256"])["same_snapshot"]
    alias = tmp_path / "alias"
    alias.symlink_to(old, target_is_directory=True)
    with pytest.raises(ValueError, match="ordinary"):
        report.compare(old, body["sha256"], alias, body["sha256"])
    other = tmp_path / "document"
    broken = deepcopy(body)
    broken["files"][0].update(path="generation/never-persist/example.json", kind="document")
    digest = seal(other, broken)
    with pytest.raises(ValueError, match="file kind"):
        report.compare(old, body["sha256"], other, digest)
