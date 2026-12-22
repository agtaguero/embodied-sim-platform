"""A second credential or a list of sealed bytes alone cannot establish recoverability."""

from contextlib import nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call
from uuid import uuid4

import pytest

from local_platform.cluster_execution.artifacts import digest
from local_platform.migration import object_recovery as recovery, postgres_backup as backup
from local_platform.migration.materialize import BINDING, binding
from local_platform.migration.snapshot import write_document
from local_platform.persistence.freeze import MARKER


def storage(url, bucket="data"):
    return SimpleNamespace(client=SimpleNamespace(meta=SimpleNamespace(endpoint_url=url)),
                           bucket=bucket, exact=Mock(), close=Mock())


def member():
    return {"path": "content", "object_key": "original", "version_id": "v-1", "size_bytes": 2,
            "sha256": "c" * 64}


@pytest.mark.parametrize("endpoint", ["https://one.invalid/", "https://ONE.INVALID.:443", "https://one.invalid"])
def test_same_reader_and_bucket_cannot_supply_a_second_copy(monkeypatch, endpoint):
    primary, replica = storage("https://one.invalid"), storage(endpoint)
    monkeypatch.setattr(recovery, "S3Versions", Mock(side_effect=[primary, replica]))
    with pytest.raises(ValueError, match="same"):
        recovery.verify_versions([{"files": [member()]}], "first", replica="second")
    for store in (primary, replica):
        store.close.assert_called_once_with()
        store.exact.assert_not_called()


@pytest.mark.parametrize("revisions", [[], [{"files": []}]])
def test_empty_revisions_do_not_certify_an_unread_replica(monkeypatch, revisions):
    monkeypatch.setattr(recovery, "S3Versions", factory := Mock())
    assert recovery.verify_versions(revisions, "first", replica="second") is False
    factory.assert_not_called()


@pytest.mark.parametrize("second", ["none", "bucket", "reader", "unavailable"])
def test_replica_requires_the_exact_same_versions_from_both_locations(monkeypatch, second):
    primary = storage("https://one.invalid")
    replica = storage("https://one.invalid", "other") if second == "bucket" else storage("https://two.invalid")
    monkeypatch.setattr(recovery, "S3Versions", Mock(side_effect=[primary, replica]))
    revisions = [{"files": [member(), dict(member(), object_key="other", version_id="v-2")]}]
    if second == "unavailable":
        replica.exact.side_effect = [None, ValueError("missing version")]
        with pytest.raises(ValueError, match="missing version"):
            recovery.verify_versions(revisions, "first", replica="second")
    elif second == "none":
        assert recovery.verify_versions(revisions, "first") is False
        replica.exact.assert_not_called()
    else:
        assert recovery.verify_versions(revisions, "first", replica="second") is True
    checks = [call("original", "v-1", 2, "c" * 64), call("other", "v-2", 2, "c" * 64)]
    for store in ([primary] if second == "none" else [primary, replica]):
        assert store.exact.call_args_list == checks
        store.close.assert_called_once_with()


def catalogue():
    source, artifact, upload = (str(uuid4()) for _ in range(3))
    meta = {"source_id": source, "snapshot_sha256": "b" * 64}
    entry = member()
    manifest = {
        "schema_version": 1, "artifact_id": artifact, "revision": 1, "project_id": "demo",
        "provenance_kind": "IMPORT", "provenance": dict(meta, actor_id="domain-import", upload_session=upload),
        "files": [entry],
    }
    row = ("demo", artifact, 1, upload, "domain-import", "IMPORT", meta, 1, 2, manifest, digest(manifest), [entry])
    binding = dict(entry, digest=entry["sha256"], bytes=2, kind="artifact", project_id="demo", artifact_id=artifact,
                   revision=1, file_path="content", bound_digest=entry["sha256"], manifest=manifest,
                   manifest_sha256=digest(manifest), upload_id=upload, actor_id="domain-import",
                   request_key="legacy:" + source + ":" + entry["sha256"], provenance_kind="IMPORT",
                   provenance=meta, declared_bytes=2, file_count=1, member="content")
    aliases = [dict(binding, path=name, legacy_path=name) for name in ("runs/a", "runs/b")]
    return row, aliases


def frozen_db(row, aliases, *, empty=False):
    db = MagicMock()
    source = row[6]["source_id"]
    authority = {"state": "ACTIVE", "instance_id": "bound", "source_id": None if empty else source,
                 "snapshot_sha256": None if empty else row[6]["snapshot_sha256"]}

    def execute(query, *args):
        result = MagicMock()
        if "FROM domain_authority" in query and "FOR UPDATE" in query:
            fields = query.partition(" FROM")[0].removeprefix("SELECT ").split(",")
            result.fetchone.return_value = tuple(authority[name.strip().partition("::")[0]] for name in fields)
        elif "FROM domain_authority" in query:
            result.fetchone.return_value = (source, row[6]["snapshot_sha256"])
        elif "FROM historical_files" in query:
            result.__iter__.return_value = [(path, "c" * 64, 2, "artifact") for path in ("runs/a", "runs/b")]
        else:
            result.fetchone.return_value = None
        return result

    def cursor(*, name, **kwargs):
        rows = MagicMock()
        rows.__enter__.return_value.__iter__.return_value = [row] if name == "frozen_object_revisions" else aliases
        return rows

    db.execute.side_effect = execute
    db.cursor.side_effect = cursor
    return db


def freeze_session(monkeypatch, db, root, row):
    from local_platform.migration import reverse

    write_document(root / "database-authority.json", {"schema": "sim-platform-database-root.v1", "instance_id": "bound"})
    write_document(root / BINDING, binding({"source_id": row[6]["source_id"], "sha256": row[6]["snapshot_sha256"]}))
    monkeypatch.setattr(reverse, "connect", lambda _: nullcontext(db))
    monkeypatch.setattr(reverse, "require_schema", lambda _: None)
    monkeypatch.setattr(reverse, "DOMAIN_DRAIN", {})
    return reverse


@pytest.mark.parametrize("failure", ["missing", "wrong-digest", "legacy-freeze", "empty-binding", "empty-sqlite"])
def test_freeze_rejects_a_root_that_could_not_enter_recovery(tmp_path, monkeypatch, failure):
    row, aliases = catalogue()
    db = frozen_db(row, aliases, empty=failure.startswith("empty"))
    reverse = freeze_session(monkeypatch, db, tmp_path, row)
    if failure in {"missing", "empty-sqlite"}:
        (tmp_path / BINDING).unlink()
    if failure == "empty-sqlite":
        (tmp_path / "platform.sqlite3").touch()
    elif failure == "wrong-digest":
        write_document(tmp_path / BINDING, binding({"source_id": row[6]["source_id"], "sha256": "0" * 64}))
    elif failure == "legacy-freeze":
        (tmp_path / MARKER).touch()
    with pytest.raises(ValueError, match="file root"):
        reverse.freeze_target("target", tmp_path)
    assert not any(c.args[0].startswith("UPDATE domain_authority") for c in db.execute.call_args_list)


@pytest.mark.parametrize("paths", [0, 1, 2])
def test_freeze_preserves_import_repair_until_every_path_is_bound(tmp_path, monkeypatch, paths):
    row, aliases = catalogue()
    # FULL JOIN retains rows from historical_files when the binding side is absent.
    for alias in aliases[paths:]:
        alias["legacy_path"] = None
    db = frozen_db(row, aliases)
    reverse = freeze_session(monkeypatch, db, tmp_path, row)
    if paths < 2:
        with pytest.raises(ValueError, match="historical mapping"):
            reverse.freeze_target("target", tmp_path)
    else:
        reverse.freeze_target("target", tmp_path)
    writes = [c for c in db.execute.call_args_list if c.args[0].startswith("UPDATE domain_authority")]
    assert len(writes) == int(paths == 2)


@pytest.mark.parametrize("fault", ["lost-alias", "missing-all", "unbound-file", "different-version", "wrong-project"])
def test_frozen_import_must_cover_the_original_paths_even_when_objects_are_sealed(fault):
    row, aliases = catalogue()
    if fault == "lost-alias":
        aliases.pop()
    elif fault == "missing-all":
        aliases.clear()
    elif fault == "unbound-file":
        aliases[-1]["legacy_path"] = None
    elif fault == "different-version":
        aliases[-1]["version_id"] = "changed"
    else:
        aliases[-1]["project_id"] = "other"
    with pytest.raises(ValueError, match="Historical|historical"):
        recovery.frozen_revisions(frozen_db(row, aliases))


def test_two_paths_can_retain_one_exact_historical_object():
    row, aliases = catalogue()
    revision, = recovery.frozen_revisions(frozen_db(row, aliases))
    assert revision["manifest_sha256"] == row[10]
    assert revision["files"] == [member()]


LATE_CHANGES = ("add", "remove", "replace", "rewrite")


@pytest.mark.parametrize("mode", ["local", "missing", "changed", "cold", "unbound", "wrong-size"])
def test_backup_requires_the_checked_resource_at_its_own_path(tmp_path, monkeypatch, mode):
    from local_platform.migration import files

    source, destination = tmp_path / "files", tmp_path / "output"
    data = b"sample"
    checksum = sha256(data).hexdigest()
    path = "resources/blobs/" + checksum
    blob = source / path
    blob.parent.mkdir(parents=True)
    if mode in ("local", "changed"):
        blob.write_bytes(b"edited" if mode == "changed" else data)
    opened = Mock(wraps=files.regular_stream)
    monkeypatch.setattr(files, "regular_stream", opened)
    declared = {"sha256": checksum, "size_bytes": len(data)}
    stored = dict(member(), sha256=checksum, size_bytes=len(data) + int(mode == "wrong-size"))
    revisions = [{"files": [stored]}] if mode in ("cold", "unbound", "wrong-size") else []
    primary = storage("https://one.invalid")
    monkeypatch.setattr(recovery, "S3Versions", Mock(return_value=primary))
    db = MagicMock()

    def execute(query):
        if "FROM domain_authority" in query:
            return Mock(fetchone=lambda: ("FROZEN", str(uuid4()), None, None))
        if "pg_export_snapshot" in query:
            return Mock(fetchone=lambda: ("point",))
        if "FROM sim_resources.versions" in query:
            return [("checked", json.dumps({"data": {"files": [declared]}}))]
        if "FROM retained_domain_files" in query:
            return [] if mode == "unbound" else [(path, checksum, stored["size_bytes"])]
        assert query.startswith("SET TRANSACTION")

    db.execute.side_effect = execute
    monkeypatch.setattr(backup, "connect", lambda _: nullcontext(db))
    monkeypatch.setattr(backup, "require_schema", Mock())
    monkeypatch.setattr(backup, "check_file_root", Mock())
    monkeypatch.setattr(backup, "tool_environment", lambda _: nullcontext({}))
    monkeypatch.setattr(backup, "table_evidence", lambda _: {"sim_resources.resource_file_checks": {"rows": 1}})
    monkeypatch.setattr(backup, "sequence_evidence", lambda _: {})
    monkeypatch.setattr(backup, "frozen_revisions", lambda _: revisions)
    monkeypatch.setattr(backup.subprocess, "run",
                        lambda args, **kw: Path(args[args.index("--file") + 1]).write_bytes(b"archive"))
    if mode in ("local", "cold"):
        receipt = backup.backup("mock", source, destination, object_credential="first")
        assert receipt["object_revisions"] == len(revisions)
        if mode == "cold":
            primary.exact.assert_called_once_with("original", "v-1", len(data), checksum)
    else:
        with pytest.raises(ValueError, match="resources/blobs"):
            backup.backup("mock", source, destination, object_credential="first")
        assert not destination.exists() and not list(tmp_path.glob(".pg-backup-*"))
        primary.exact.assert_not_called()
    assert sum(item.args[0] == blob for item in opened.call_args_list) == int(blob.exists())


@pytest.mark.parametrize("mode", [
    "empty", "same", "complete", "partial", "bad-read", "lock", "concurrent-directory", *LATE_CHANGES,
])
def test_backup_receipt_and_publication_require_completed_checks(tmp_path, monkeypatch, mode):
    from local_platform.migration import files

    source, destination = tmp_path / "files", tmp_path / "output"
    payload = source / "runs/run/result.bin"
    payload.parent.mkdir(parents=True)
    payload.write_bytes(b"first")
    opened = Mock(wraps=files.regular_stream)
    monkeypatch.setattr(files, "regular_stream", opened)
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [("FROZEN", str(uuid4()), None, None), ("point",)]
    monkeypatch.setattr(backup, "connect", lambda _: nullcontext(db))
    monkeypatch.setattr(backup, "require_schema", Mock())
    monkeypatch.setattr(backup, "check_file_root", Mock())
    monkeypatch.setattr(backup, "tool_environment", lambda _: nullcontext({}))
    monkeypatch.setattr(backup, "pg_tool", lambda _: "mock-dump")
    monkeypatch.setattr(backup, "table_evidence", lambda _: {})
    monkeypatch.setattr(backup, "sequence_evidence", lambda _: {})

    def dump(args, **kwargs):
        assert mode != "partial"
        Path(args[args.index("--file") + 1]).write_bytes(b"test archive")
        if mode == "lock":
            from local_platform.persistence.freeze import OWNER
            (source / OWNER).rename(tmp_path / "prior-lock")
        if mode == "concurrent-directory":
            destination.mkdir()

    monkeypatch.setattr(backup.subprocess, "run", dump)
    if mode == "partial":
        monkeypatch.setattr(backup, "frozen_revisions", Mock(side_effect=ValueError("partial history")))
    else:
        revisions = [] if mode == "empty" else [{"files": [member()]}]
        monkeypatch.setattr(backup, "frozen_revisions", lambda _: revisions)
    primary = storage("https://one.invalid")
    replica = storage("https://one.invalid" if mode == "same" else "https://two.invalid")

    def mutate_during_read(*args, **kwargs):
        if mode == "add":
            (payload.parent / "extra").write_bytes(b"late")
        elif mode == "remove":
            payload.unlink()
        elif mode == "replace":
            payload.rename(tmp_path / "previous")
            payload.write_bytes(b"first")
        elif mode == "rewrite":
            before = payload.stat()
            payload.write_bytes(b"other")
            os.utime(payload, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))

    if mode in LATE_CHANGES:
        replica.exact.side_effect = mutate_during_read
    if mode == "bad-read":
        replica.exact.side_effect = ValueError("version changed")
    monkeypatch.setattr(recovery, "S3Versions", Mock(side_effect=[primary, replica]))
    options = {"object_credential": "first", "recovery_object_credential": "second"}
    if mode == "concurrent-directory":
        with pytest.raises(FileExistsError):
            backup.backup("mock", source, destination, **options)
        assert destination.is_dir() and not list(destination.iterdir())
    elif mode in LATE_CHANGES:
        with pytest.raises(ValueError, match="changed"):
            backup.backup("mock", source, destination, **options)
        replica.exact.assert_called_once()
        assert not destination.exists() and not list(tmp_path.glob(".pg-backup-*"))
    elif mode in ("partial", "same", "bad-read", "lock"):
        with pytest.raises(ValueError, match="partial history|same|version changed|ownership lock changed"):
            backup.backup("mock", source, destination, **options)
        assert not destination.exists()
    else:
        receipt = backup.backup("mock", source, destination, **options)
        assert receipt["replica_checked"] is (mode == "complete")
        assert backup.read_recovery(destination)[1] == receipt["sha256"]
    if mode == "complete" or mode in LATE_CHANGES:
        assert sum(item.args[0] == payload for item in opened.call_args_list) == 1
