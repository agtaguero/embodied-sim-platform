"""Snapshot storage tests use synthetic evidence; no native score claims."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import math
import os
import sqlite3
import threading

from fastapi import HTTPException
import pytest

from local_platform.evaluation.comparison import reports as report_module
from local_platform.evaluation.comparison.reports import ComparisonReportStore, NODE_CODEC, REPORT_SCHEMA, SCHEMA, _NodeReader, _NodeWriter, _json
from local_platform.evaluation_protocols import digest


class SyntheticCore:
    def __init__(self):
        result = {"integer": 1, "float": 1.0, "negative_zero": -0.0,
            "literal_ref": ["r", "a" * 64], "literal_dict": ["d", {"nested": ["l", []]}],
            "literal_object_ref": {"$ref": "a" * 64},
            "unicode": "历史证据", "configuration": {"values": list(range(60))},
            "scalar_types": [None, False, True, 0, "0", [], {}]}
        self.values = {name: [{"case_id": f"case-{index}", "task_id": "test-task", "eval_seed": 7,
            "episode_index": index, "condition_issues": [], "result": deepcopy(result),
            "attempts": [{"ordinal": 1, "result": deepcopy(result)}],
            "conditions": {"actual": deepcopy(result)}} for index in range(3)] for name in ("left", "right")}
        self.calls = 0

    def compare(self, ids, *, case_sink):
        self.calls += 1
        for identifier in ids:
            for index, case in enumerate(self.values[identifier]):
                case_sink(identifier, index, case)
        return {"schema_version": "old-summary", "sha256": "ignored", "execution_ids": ids,
            "same_conditions": True, "official_benchmark_score": False,
            "executions": [{"id": identifier, "case_count": len(self.values[identifier]), "source_kind": "test",
                "runtime_identity": {"sha256": "a" * 64}, "protocol": {"sha256": "b" * 64}, "conditions_complete": True,
                "group_summaries": {"tasks": [{"id": "test-task"}]}} for identifier in ids]}


@pytest.fixture
def reports(tmp_path):
    return ComparisonReportStore(SyntheticCore(), tmp_path / "reports")


def _export(reports, report_id):
    file, headers = reports.open_export(report_id)
    with file:
        raw = file.read()
    assert len(raw) == int(headers["Content-Length"])
    return json.loads(raw), raw


def _decode_export(value, nodes):
    if not isinstance(value, list):
        return value
    tag, payload = value
    if tag == "r":
        encoded = nodes[payload]
        assert digest(encoded) == payload
        return _decode_export(encoded, nodes)
    if tag == "d":
        return {key: _decode_export(item, nodes) for key, item in payload.items()}
    assert tag == "l"
    return [_decode_export(item, nodes) for item in payload]


def test_snapshot_export_and_pages_roundtrip_exact_json_types(reports):
    snapshot = reports.create(["left", "right"])
    assert snapshot["schema_version"] == SCHEMA and snapshot["report_schema_version"] == REPORT_SCHEMA
    assert snapshot["id"] == "pcr-" + snapshot["sha256"]
    assert snapshot["download_url"].endswith(snapshot["id"] + "/export")
    assert snapshot["expires_at"] > snapshot["created_at"]
    assert all("cases" not in item and "case_refs" not in item for item in snapshot["executions"])
    assert "nodes" not in snapshot
    exported, raw = _export(reports, snapshot["id"])
    assert len(raw) == snapshot["bytes"]
    assert exported["schema_version"] == REPORT_SCHEMA and exported["node_codec"] == NODE_CODEC
    assert exported["sha256"] == digest({key: item for key, item in exported.items() if key != "sha256"})
    assert exported["sha256"] == snapshot["sha256"]
    for execution in exported["executions"]:
        values = [_decode_export(["r", identity], exported["nodes"]) for identity in execution["case_refs"]]
        assert _json(values) == _json(reports.core.values[execution["id"]])
    page = reports.cases(snapshot["id"], "right", offset=1, limit=2)
    assert (page["total"], page["offset"], page["limit"]) == (3, 1, 2)
    assert _json(page["items"]) == _json(reports.core.values["right"][1:])
    result = page["items"][0]["result"]
    assert type(result["integer"]) is int and type(result["float"]) is float
    assert math.copysign(1, result["negative_zero"]) == -1
    result["configuration"]["values"].append("only this copy")
    assert page["items"][0]["attempts"][0]["result"] != result
    assert reports.cases(snapshot["id"], "right", offset=99)["items"] == []


def test_identical_content_reuses_snapshot_and_restart_has_no_source_dependency(reports):
    one = reports.create(["left", "right"])
    assert reports.create(["left", "right"]) == one
    _, before = _export(reports, one["id"])
    reports.core.values.clear()
    restarted = ComparisonReportStore(None, reports.directory)
    assert restarted.get(one["id"]) == one
    assert len(restarted.cases(one["id"], "left")["items"]) == 3
    assert _export(restarted, one["id"])[1] == before
    assert len(list(reports.directory.glob("pcr-*"))) == 1


def test_task_page_pairs_physical_evidence_without_pairing_by_position_or_ambiguous_slot(reports):
    cases = reports.core.values
    cases["right"].reverse()
    cases["right"][0]["conditions"]["actual"] = {"state": "other"}
    cases["left"][1]["condition_issues"] = ["missing proof"]
    for key in ("third", "fourth"):
        cases[key] = deepcopy(cases["right"])
    ids = list(cases)
    report = reports.create(ids)
    def read(offset):
        return reports.task_episodes(report["id"], "test-task", offset, 1)
    first = read(0)
    assert first["total"] == 5 and set(first["items"][0]["cases"]) == set(ids)
    assert len(read(1)["items"][0]["cases"]) in {1, 3}
    assert read(6)["items"] == []
    cases["left"].append(deepcopy(cases["left"][0]))
    report = reports.create(ids)
    zeros = [v for v in reports.task_episodes(report["id"], "test-task")["items"] if v["episode_index"] == 0]
    assert len(zeros) == 5 and all(len(row["cases"]) == 1 for row in zeros)


def test_frozen_source_ledger_mutation_and_deletion_do_not_change_snapshot(evaluation_comparison_saved, tmp_path):
    left, right = [evaluation_comparison_saved.create(name) for name in ("left", "right")]
    for value in (left, right):
        evaluation_comparison_saved.attempt(value, 0, status="failed", deleted=True)
        evaluation_comparison_saved.attempt(value, 0, ordinal=2, status="cancelled")
        evaluation_comparison_saved.attempt(value, 0, ordinal=3)
        evaluation_comparison_saved.attempt(value, 1, success=False)
    original = evaluation_comparison_saved.service.compare(["left", "right"])
    before, changes = list(evaluation_comparison_saved.store.db.iterdump()), evaluation_comparison_saved.store.db.total_changes
    reports = ComparisonReportStore(evaluation_comparison_saved.service, tmp_path / "reports")
    snapshot = reports.create(["left", "right"])
    assert before == list(evaluation_comparison_saved.store.db.iterdump()) and evaluation_comparison_saved.store.db.total_changes == changes
    for item in original["executions"]:
        assert reports.cases(snapshot["id"], item["id"])["items"] == item["cases"]
    _, raw = _export(reports, snapshot["id"])
    with evaluation_comparison_saved.store.db:
        evaluation_comparison_saved.store.db.execute("DELETE FROM protocol_case_attempts")
        evaluation_comparison_saved.store.db.execute("DELETE FROM protocol_executions")
    restarted = ComparisonReportStore(evaluation_comparison_saved.service, reports.directory)
    assert restarted.get(snapshot["id"]) == snapshot
    assert _export(restarted, snapshot["id"])[1] == raw
    assert restarted.cases(snapshot["id"], "left")["items"] == original["executions"][0]["cases"]


@pytest.mark.parametrize("operation", ["get", "cases", "open_export"])
@pytest.mark.parametrize("filename", ["report.json", "index.sqlite3", "metadata.json"])
@pytest.mark.parametrize("same_fingerprint", [False, True])
def test_changed_cached_files_fail_closed(reports, operation, filename, same_fingerprint, monkeypatch):
    if same_fingerprint:
        original = report_module._fingerprint
        fingerprints = {}

        def unchanged(file):
            value = original(file)
            return fingerprints.setdefault(value[:2], value)

        # Deterministically reproduce filesystems whose timestamps share a tick.
        monkeypatch.setattr(report_module, "_fingerprint", unchanged)
    snapshot = reports.create(["left", "right"])
    reports.get(snapshot["id"])  # Populate the successful content cache first.
    path = reports.directory / snapshot["id"] / filename
    before = path.stat()
    path.chmod(0o600)
    with path.open("r+b") as file:
        file.seek(10)
        file.write(b"damaged")
    if same_fingerprint:
        path.chmod(before.st_mode)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert path.stat().st_size == before.st_size
        assert path.stat().st_mode == before.st_mode
    with pytest.raises(HTTPException) as error:
        getattr(reports, operation)(snapshot["id"], *(["left"] if operation == "cases" else []))
    assert error.value.status_code == 409


def test_resealed_changed_content_cannot_reuse_canonical_export_cache(reports):
    snapshot = reports.create(["left", "right"])
    reports.get(snapshot["id"])
    directory = reports.directory / snapshot["id"]
    report = directory / "report.json"
    raw = report.read_bytes().replace(b'"left"', b'"evil"', 1)
    report.chmod(0o600)
    report.write_bytes(raw)
    report.chmod(0o400)
    metadata = directory / "metadata.json"
    meta = json.loads(metadata.read_bytes())
    meta.pop("sha256")
    meta["files"]["report.json"]["sha256"] = hashlib.sha256(raw).hexdigest()
    metadata.chmod(0o600)
    metadata.write_bytes(_json({**meta, "sha256": hashlib.sha256(_json(meta)).hexdigest()}))
    metadata.chmod(0o400)
    # Self-consistent file metadata cannot bypass the frozen canonical report ID.
    with pytest.raises(HTTPException) as error:
        reports.get(snapshot["id"])
    assert error.value.status_code == 409 and "导出身份摘要不匹配" in error.value.detail


@pytest.mark.parametrize("filename", ["report.json", "index.sqlite3", "metadata.json"])
def test_missing_files_are_gone(reports, filename):
    snapshot = reports.create(["left", "right"])
    (reports.directory / snapshot["id"] / filename).unlink()
    with pytest.raises(HTTPException) as error:
        reports.get(snapshot["id"])
    assert error.value.status_code == 410


def test_paths_symlinks_and_invalid_pagination_are_rejected(reports, tmp_path):
    snapshot = reports.create(["left", "right"])
    for identity in ("../x", "/tmp/x", "pcr-" + "A" * 64, snapshot["id"] + "/../x"):
        with pytest.raises(HTTPException) as error:
            reports.get(identity)
        assert error.value.status_code == 422
    with pytest.raises(HTTPException) as error:
        reports.cases(snapshot["id"], "unknown")
    assert error.value.status_code == 404
    assert reports.cases(snapshot["id"], "left", 2**63 - 1)["items"] == []
    for offset, limit in ((-1, 20), (2**63, 20), (0, 0), (0, 101), (False, 20), (0, 1.5)):
        with pytest.raises(HTTPException) as error:
            reports.cases(snapshot["id"], "left", offset, limit)
        assert error.value.status_code == 422
    path = reports.directory / snapshot["id"] / "report.json"
    retained = tmp_path / "retained-report.json"
    path.rename(retained)
    path.symlink_to(retained)
    with pytest.raises(HTTPException) as error:
        reports.get(snapshot["id"])
    assert error.value.status_code == 409 and retained.exists()
    link_id = "pcr-" + "a" * 64
    (reports.directory / link_id).symlink_to(reports.directory / snapshot["id"], target_is_directory=True)
    with pytest.raises(HTTPException) as error:
        reports.get(link_id)
    assert error.value.status_code == 409


def test_create_lock_is_nonblocking_across_store_instances(reports):
    other = ComparisonReportStore(reports.core, reports.directory)
    with reports._create_lock():
        with pytest.raises(HTTPException) as error:
            other.create(["left", "right"])
    assert error.value.status_code == 503 and error.value.headers["Retry-After"] == "2"
    assert reports.core.calls == 0


def test_crashed_staging_cleanup_preserves_unknown_entries_and_symlinks(reports, tmp_path):
    stale = reports.directory / ".staging-abcdefgh"
    stale.mkdir()
    (stale / "index.sqlite3").write_bytes(b"incomplete private index")
    unknown = reports.directory / ".staging-abcd1234"
    unknown.mkdir()
    (unknown / "unrelated.txt").write_text("preserve")
    target = tmp_path / "retained"
    target.mkdir()
    (target / "index.sqlite3").write_bytes(b"not owned")
    link = reports.directory / ".staging-12345678"
    link.symlink_to(target, target_is_directory=True)
    linked_child = reports.directory / ".staging-87654321"
    linked_child.mkdir()
    (linked_child / "index.sqlite3").symlink_to(target / "index.sqlite3")
    reports.create(["left", "right"])
    assert not stale.exists()
    assert (unknown / "unrelated.txt").read_text() == "preserve"
    assert link.is_symlink() and (linked_child / "index.sqlite3").is_symlink()
    assert (target / "index.sqlite3").read_bytes() == b"not owned"


@pytest.mark.parametrize("bad_metadata", [False, True])
def test_report_shaped_unknown_directory_is_never_claimed(reports, bad_metadata):
    unknown = reports.directory / ("pcr-" + "a" * 64)
    unknown.mkdir()
    note = unknown / "unrelated-user-note.txt"
    note.write_text("preserve")
    if bad_metadata:
        (unknown / "metadata.json").write_text("not a valid report")
    reports.create(["left", "right"])
    assert note.read_text() == "preserve"
    if bad_metadata:
        assert (unknown / "metadata.json").read_text() == "not a valid report"


@pytest.mark.parametrize("addition", ["file", "directory", "symlink"])
def test_expired_report_with_unknown_contents_is_retained(reports, monkeypatch, tmp_path, addition):
    now = 1_800_000_000
    monkeypatch.setattr("local_platform.evaluation.comparison.reports.time.time", lambda: now)
    old = reports.create(["left", "right"])
    extra = reports.directory / old["id"] / "unknown"
    if addition == "file":
        extra.write_text("user note")
    elif addition == "directory":
        extra.mkdir()
        (extra / "note.txt").write_text("user note")
    else:
        target = tmp_path / "retained-note.txt"
        target.write_text("user note")
        extra.symlink_to(target)
    now += reports.limits.ttl_seconds + 1
    reports.core.values["left"][0]["case_id"] = "new-evidence"
    reports.create(["left", "right"])
    assert extra.exists()
    if addition == "symlink":
        assert extra.is_symlink() and target.read_text() == "user note"


def test_eviction_preserves_already_open_download_and_oldest_order(reports):
    reports.limits = replace(reports.limits, max_reports=1)
    first = reports.create(["left", "right"])
    file, _ = reports.open_export(first["id"])
    reports.core.values["left"][0]["case_id"] = "new-evidence"
    second = reports.create(["left", "right"])
    assert first["id"] != second["id"]
    with pytest.raises(HTTPException) as error:
        reports.get(first["id"])
    assert error.value.status_code == 410
    with file:
        assert json.load(file)["sha256"] == first["sha256"]
    assert reports.get(second["id"]) == second


def test_page_connect_and_read_finish_before_concurrent_publication_eviction(reports, monkeypatch):
    reports.limits = replace(reports.limits, max_reports=1)
    first = reports.create(["left", "right"])
    expected = deepcopy(reports.core.values["left"])
    other = ComparisonReportStore(reports.core, reports.directory, reports.limits)
    reports.core.values["left"][0]["case_id"] = "new-evidence"
    build_started, allow_build = threading.Event(), threading.Event()
    built, page_connect, allow_page = threading.Event(), threading.Event(), threading.Event()
    compare, connect = reports.core.compare, sqlite3.connect

    def paused_compare(*args, **kwargs):
        build_started.set()
        assert allow_build.wait(5)
        result = compare(*args, **kwargs)
        built.set()
        return result

    def paused_connect(path, *args, **kwargs):
        if str(path).startswith("file:/proc/self/fd/"):
            page_connect.set()
            assert allow_page.wait(5)
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(reports.core, "compare", paused_compare)
    monkeypatch.setattr("local_platform.evaluation.comparison.reports.sqlite3.connect", paused_connect)
    with ThreadPoolExecutor(max_workers=2) as executor:
        creation = executor.submit(other.create, ["left", "right"])
        try:
            assert build_started.wait(5)
            reading = executor.submit(reports.cases, first["id"], "left")
            # Old pages remain available while another report is being built.
            assert page_connect.wait(5)
            allow_build.set()
            assert built.wait(5)
            assert not creation.done()
            allow_page.set()
            assert reading.result(timeout=5)["items"] == expected
            second = creation.result(timeout=5)
        finally:
            allow_build.set()
            allow_page.set()
    assert second["id"] != first["id"] and not (reports.directory / first["id"]).exists()
    assert other.get(second["id"]) == second


def test_cache_byte_quota_evicts_oldest_and_ttl_rejects_expired(reports, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr("local_platform.evaluation.comparison.reports.time.time", lambda: now)
    first = reports.create(["left", "right"])
    meta = json.loads((reports.directory / first["id"] / "metadata.json").read_bytes())
    reports.limits = replace(reports.limits, max_cache_bytes=meta["storage_bytes"] + 4096)
    reports.core.values["left"][0]["case_id"] = "different"
    now += 1
    second = reports.create(["left", "right"])
    assert not (reports.directory / first["id"]).exists()
    now += reports.limits.ttl_seconds + 1
    with pytest.raises(HTTPException) as error:
        reports.get(second["id"])
    assert error.value.status_code == 410
    third = reports.create(["left", "right"])
    assert third["id"] == second["id"] and third["created_at"] > second["created_at"]


@pytest.mark.parametrize("limits,status", [({"max_report_bytes": 128}, 413), ({"max_cache_bytes": 128}, 507)])
def test_quota_failure_cleans_only_own_staging(tmp_path, limits, status):
    reports = ComparisonReportStore(SyntheticCore(), tmp_path / "reports", limits)
    retained = reports.directory / "unrelated.txt"
    retained.write_text("retain")
    with pytest.raises(HTTPException) as error:
        reports.create(["left", "right"])
    assert error.value.status_code == status
    assert not list(reports.directory.glob(".staging-*"))
    assert not list(reports.directory.glob("pcr-*"))
    assert retained.read_text() == "retain"


def test_core_failure_cleans_staging_and_preserves_http_status(reports, monkeypatch):
    def fail(*args, **kwargs):
        kwargs["case_sink"]("left", 0, reports.core.values["left"][0])
        raise HTTPException(409, "source rejected")
    monkeypatch.setattr(reports.core, "compare", fail)
    with pytest.raises(HTTPException) as error:
        reports.create(["left", "right"])
    assert error.value.detail == "source rejected"
    assert not list(reports.directory.glob(".staging-*"))
    assert not list(reports.directory.glob("pcr-*"))


def test_codec_depth_invalid_types_and_node_closure():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE nodes (sha256 TEXT PRIMARY KEY, data BLOB)")
    writer = _NodeWriter(db, 5)
    with pytest.raises(ValueError, match="深度"):
        writer.encode({"nested": [[[[[[1]]]]]]})
    for value in ({1: "bad key"}, {"value": float("nan")}, {"value": object()}):
        with pytest.raises(ValueError):
            writer.encode(value)
    identity = writer.encode({"result": list(range(60))})
    assert _NodeReader(db, 5).decode(identity) == {"result": list(range(60))}
    with pytest.raises(ValueError, match="缺失"):
        _NodeReader(db, 5).decode("f" * 64)
    db.execute("UPDATE nodes SET data=? WHERE sha256=?", (b'[]', identity))
    with pytest.raises(ValueError, match="摘要"):
        _NodeReader(db, 5).decode(identity)
    dangling = _json(["d", {"child": ["r", "f" * 64]}])
    db.execute("INSERT INTO nodes VALUES (?, ?)", (hashlib.sha256(dangling).hexdigest(), dangling))
    with pytest.raises(ValueError, match="缺失"):
        _NodeReader(db, 5).decode(hashlib.sha256(dangling).hexdigest())
    db.close()


def test_normal_pages_rehash_contents_and_reuse_canonical_export_check(reports, monkeypatch):
    snapshot = reports.create(["left", "right"])
    reports.get(snapshot["id"])
    original = report_module._file_hash
    hashes = []

    def checked(file):
        value = original(file)
        hashes.append(value)
        return value

    def forbidden(*args):
        pytest.fail("unchanged verified content should reuse its canonical export check")

    monkeypatch.setattr(report_module, "_file_hash", checked)
    monkeypatch.setattr(reports, "_verify_export", forbidden)
    assert reports.get(snapshot["id"]) == snapshot
    assert reports.cases(snapshot["id"], "left", 0, 1)["items"] == reports.core.values["left"][:1]
    assert _export(reports, snapshot["id"])[0]["sha256"] == snapshot["sha256"]
    assert len(hashes) == 6 and hashes[:2] == hashes[2:4] == hashes[4:]
