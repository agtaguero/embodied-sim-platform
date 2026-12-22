"""Exercise SQLite handoff and rollback fences without external databases."""

from contextlib import closing, contextmanager, nullcontext
from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
import sqlite3
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.migration import importer, reverse
from local_platform.migration.files import object_path
from local_platform.migration.materialize import materialize
from local_platform.migration.snapshot import capture, database_snapshot, historical_snapshot, verify_snapshot
from local_platform.migration.tables import domain_tables, measure
from local_platform.persistence.freeze import MARKER, OWNER, ownership


@pytest.mark.parametrize("changed", ["document", "history", "line-order", "last-newline"])
def test_import_uses_only_the_bytes_checked_in_the_write_transaction(tmp_path, changed):
    source, vault = tmp_path / "source", tmp_path / "vault"
    (source / "generation").mkdir(parents=True)
    document = b'{"value":"old"}'
    (source / "generation/dataset-pins.json").write_bytes(document)
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    with closing(sqlite3.connect(source / "cluster-attempts.sqlite3")) as db, db:
        db.execute("CREATE TABLE old_records(id INTEGER PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO old_records VALUES(1, 'old'), (2, 'old')")
    manifest = capture(source, vault)
    verify_snapshot(vault, manifest)
    path = (object_path(vault, manifest["files"][0]["sha256"]) if changed == "document"
            else vault / manifest["history"]["cluster"]["snapshot"])
    original = path.read_bytes()
    replacement = original.replace(b'"old"', b'"new"')
    if changed == "line-order":
        replacement = b"".join(reversed(original.splitlines(keepends=True)))
    elif changed == "last-newline":
        replacement = original[:-1]
    assert original != replacement
    path.write_bytes(replacement)

    class Target(sqlite3.Connection):
        def execute(self, statement, parameters=()):
            return super().execute(statement.replace("%s", "?"), parameters)

    with closing(sqlite3.connect(":memory:", factory=Target)) as target:
        target.executescript("""
            CREATE TABLE historical_files(source_id, path, digest, bytes, kind, PRIMARY KEY(source_id, path));
            CREATE TABLE domain_documents(namespace, name, contents, sha256, PRIMARY KEY(namespace, name));
            CREATE TABLE historical_records(source_id, domain, collection, key, document, digest,
                                             PRIMARY KEY(source_id, domain, collection, key));
        """)
        with pytest.raises(ValueError, match="bytes changed"), target:
            importer.copy_files(target, vault, manifest)
            importer.copy_history(target, vault, manifest)
        for table in ("historical_files", "domain_documents", "historical_records"):
            assert target.execute("SELECT 1 FROM " + table).fetchone() is None
        path.write_bytes(original)
        with target:
            importer.copy_files(target, vault, manifest)
            importer.copy_history(target, vault, manifest)
        assert target.execute("SELECT contents FROM domain_documents").fetchone() == (document,)
        rows = target.execute("SELECT document FROM historical_records ORDER BY key")
        assert [json.loads(row[0]) for row in rows] == [{"id": i, "value": "old"} for i in (1, 2)]


def test_literal_sqlite_prefix_is_not_a_wildcard(tmp_path):
    from local_platform.migration.resource_catalog import source_write_window

    name = "db.sqlite3"
    vault = tmp_path / "vault"
    vault.mkdir(mode=0o700)
    with closing(sqlite3.connect(tmp_path / name)) as db, db:
        db.execute("CREATE TABLE sqliteJobs(id INTEGER PRIMARY KEY AUTOINCREMENT, detail TEXT)")
        db.execute("INSERT INTO sqliteJobs(detail) VALUES ('kept')")
        assert db.execute("SELECT * FROM sqlite_sequence").fetchall() == [("sqliteJobs", 1)]
    record = database_snapshot(tmp_path, vault, "runs", name)
    history = historical_snapshot(tmp_path, vault, "capacity", name)
    assert record["tables"] == {"sqliteJobs": measure([(1, "kept")])}
    assert history["count"] == 1
    assert json.loads((vault / history["snapshot"]).read_bytes()) == {
        "collection": "sqliteJobs", "key": [1], "document": {"id": 1, "detail": "kept"}
    }
    db_path = vault / record["snapshot"]
    target = Mock()
    target.execute.return_value.fetchall.return_value = []
    with closing(sqlite3.connect(db_path)) as db, pytest.raises(ValueError, match="sim_runs.sqliteJobs"):
        domain_tables(db, target, "sim_runs", snapshot=record)
    with pytest.raises(ValueError, match="schema changed"), source_write_window(tmp_path / name, db_path, {}, {}):
        pytest.fail("An extra application table must stop resource migration")


def test_reverse_requires_the_frozen_instance_and_snapshot(tmp_path, monkeypatch):
    source, vault, live, spare, restored = (tmp_path / k for k in ("source", "vault", "live", "spare", "restored"))
    old, new = "runs/old/recording.mp4", "runs/new/log.txt"
    (source / old).parent.mkdir(parents=True)
    (source / old).write_bytes(b"old")
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    with closing(sqlite3.connect(source / "cluster-attempts.sqlite3")) as db, db:
        db.execute("CREATE TABLE evidence(id INTEGER PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO evidence VALUES(1, 'old')")
    manifest = capture(source, vault)
    for root in (live, spare):
        materialize(vault, root)
    (live / new).parent.mkdir(parents=True)
    (live / new).write_bytes(b"after cutover")
    (live / old).unlink()
    instance = str(uuid4())

    def bind(root, identity):
        (root / "database-authority.json").write_text(json.dumps({
            "schema": "sim-platform-database-root.v1", "instance_id": identity
        }))

    bind(live, instance)
    authority = {
        "state": "FROZEN", "source_id": manifest["source_id"],
        "instance_id": instance, "snapshot_sha256": manifest["sha256"],
    }

    # Only the PostgreSQL session is simulated. Hydration, file inventory,
    # deletion and reverse publication all operate on real private file roots.
    class Database:
        transaction = nullcontext

        def execute(self, query, args=()):
            if "FROM domain_authority" in query:
                fields = query.partition("FROM")[0].removeprefix("SELECT ").strip().split(",")
                return Mock(fetchone=lambda: tuple(authority[k.strip().partition("::")[0]] for k in fields))
            if "FROM domain_documents" in query:
                return []
            if "FROM historical_artifact_refs" in query and "FROM artifact_uploads" not in query:
                return []
            if "FROM pg_catalog.pg_tables" in query:
                return Mock(fetchall=lambda: [])
            if "FROM remote_attempts" in query:
                return Mock(fetchone=lambda: native_attempt)
            assert any("FROM " + name in query for name in ("tasks", "artifact_uploads", "business_work", "business_events"))
            return Mock(fetchone=lambda: None)

    monkeypatch.setattr(reverse, "connect", lambda credential: nullcontext(Database()))
    monkeypatch.setattr(reverse, "require_schema", lambda db: None)
    alias = tmp_path / "redirect"
    alias.symlink_to(live, target_is_directory=True)
    for nested in (vault / "restored", alias / "restored"):
        with pytest.raises(ValueError, match="separate new destination"):
            reverse.reverse(None, vault, live, nested)
        assert not nested.exists()
    with pytest.raises(ValueError, match="another database"):
        reverse.reverse(None, vault, spare, restored)
    assert not restored.exists()
    bind(spare, str(uuid4()))
    with pytest.raises(ValueError, match="another database"):
        reverse.reverse(None, vault, spare, restored)
    assert not restored.exists()
    authority["snapshot_sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="frozen"):
        reverse.reverse(None, vault, live, restored)
    assert not restored.exists()
    authority["snapshot_sha256"] = manifest["sha256"]
    # Legacy controller calls can create attempts outside the versioned task ledger.
    native_attempt = (1,)
    with pytest.raises(ValueError, match="attempt history"):
        reverse.reverse(None, vault, live, restored)
    assert not restored.exists()
    native_attempt = None
    history = vault / manifest["history"]["cluster"]["snapshot"]
    original = history.read_bytes()
    with monkeypatch.context() as patch:
        def change_history(vault, manifest):
            verify_snapshot(vault, manifest)
            history.write_bytes(original.replace(b'"old"', b'"new"'))
        patch.setattr(reverse, "verify_snapshot", change_history)
        with pytest.raises(ValueError, match="bytes changed"):
            reverse.reverse(None, vault, live, restored)
        assert not restored.exists()
    history.write_bytes(original)
    assert reverse.reverse(None, vault, live, restored)["source_id"] == manifest["source_id"]
    assert (restored / "migration-history" / history.name).read_bytes() == original
    assert (restored / new).read_bytes() == b"after cutover"
    assert not (restored / old).exists()
    # A restore followed by another forward migration must retain the original evidence
    # without reactivating its SQLite attempt store or old worker credentials.
    retry = tmp_path / "retry"
    with pytest.raises(ValueError, match="history-from"):
        capture(restored, retry)
    again = capture(restored, retry, history_from=(vault, manifest["sha256"]))
    assert again["source_id"] != manifest["source_id"] and not again["history"]
    records = again["retained_history"][manifest["source_id"]]["history"]
    assert records["cluster"]["count"] == 1
    assert (retry / records["cluster"]["snapshot"]).read_bytes() == original == history.read_bytes()
    assert not (restored / "cluster-attempts.sqlite3").exists()
    assert [item["path"] for item in again["files"]] == [new]
    verify_snapshot(retry, again)


@contextmanager
def frozen_database(source, vault, live, monkeypatch):
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    manifest = capture(source, vault)
    materialize(vault, live)
    instance = str(uuid4())
    (live / "database-authority.json").write_text(json.dumps({
        "schema": "sim-platform-database-root.v1", "instance_id": instance,
    }))

    class Target(sqlite3.Connection):
        transaction = nullcontext

        def cursor(self, *, name=None):
            cursor = super().cursor()
            return closing(cursor) if name else cursor

        def execute(self, query, args=()):
            if "FROM pg_catalog.pg_tables" in query:
                return super().execute("SELECT NULL WHERE 0")
            return super().execute(query.replace(" FOR UPDATE", "").replace("::text", "").replace("%s", "?"), args)

    with closing(sqlite3.connect(":memory:", factory=Target)) as db:
        db.create_function("starts_with", 2, str.startswith)
        db.executescript("""
            CREATE TABLE domain_authority(singleton,state,instance_id,source_id,snapshot_sha256);
            CREATE TABLE tasks(id); CREATE TABLE remote_attempts(id);
            CREATE TABLE business_work(id, state); CREATE TABLE business_events(work_id, state);
            CREATE TABLE artifact_uploads(project_id,artifact_id,artifact_revision);
            CREATE TABLE historical_artifact_refs(source_id,legacy_path,project_id,artifact_id,revision,sha256,file_path);
            CREATE TABLE retained_domain_files(project_id,path,sha256,size_bytes,artifact_id,revision,file_path);
            CREATE TABLE historical_files(source_id,path,digest,bytes,kind,PRIMARY KEY(source_id,path));
            CREATE TABLE domain_documents(namespace,name,contents,sha256,PRIMARY KEY(namespace,name));
        """)
        db.execute("INSERT INTO domain_authority VALUES(1,'FROZEN',?,?,?)",
                   (instance, manifest["source_id"], manifest["sha256"]))
        monkeypatch.setattr(reverse, "connect", lambda _: nullcontext(db))
        monkeypatch.setattr(reverse, "require_schema", lambda _: None)
        yield db, manifest


@pytest.mark.parametrize("fault", ["busy", "legacy-freeze", "new-freeze", "new-lock", "volume", "identity"])
def test_reverse_owns_the_exact_frozen_volume_until_publication(tmp_path, monkeypatch, fault):
    source, vault, live, out, prior = [tmp_path / p for p in ("source", "vault", "live", "out", "prior")]
    (source / "runs").mkdir(parents=True)
    (source / "runs/a").write_bytes(b"old")
    with frozen_database(source, vault, live, monkeypatch) as (db, manifest):
        (live / "runs/a").write_bytes(b"current")
        preserve = reverse.preserve

        def interrupt(*args):
            result = preserve(*args)
            with pytest.raises(BlockingIOError):
                ownership(live, exclusive=False).close()
            if fault == "volume":
                live.rename(prior)
                copytree(prior, live)
            elif fault == "new-lock":
                (live / OWNER).rename(prior)
                (live / OWNER).touch()
            elif fault == "new-freeze":
                (live / MARKER).touch()
            elif fault == "identity":
                (live / "database-authority.json").rename(prior)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(reverse, "preserve", interrupt)
            if fault in {"busy", "legacy-freeze"}:
                patch.setattr(reverse, "verify_snapshot", Mock(side_effect=AssertionError("unexpected vault read")))
            if fault == "busy":
                with ownership(live, exclusive=False), pytest.raises(BlockingIOError):
                    reverse.reverse(None, vault, live, out)
            else:
                if fault == "legacy-freeze":
                    (live / MARKER).touch()
                with pytest.raises(ValueError, match="frozen|another database|changed"):
                    reverse.reverse(None, vault, live, out)
        assert not out.exists() and not list(tmp_path.glob(".domain-restore-*"))
        assert db.execute("SELECT state FROM domain_authority").fetchone() == ("FROZEN",)
        if fault == "volume":
            live.rename(tmp_path / "other")
            prior.rename(live)
        elif fault in {"legacy-freeze", "new-freeze"}:
            (live / MARKER).unlink()
        elif fault == "identity":
            prior.rename(live / "database-authority.json")
        elif fault == "new-lock":
            prior.replace(live / OWNER)
        assert reverse.reverse(None, vault, live, out)["source_id"] == manifest["source_id"]
        assert (out / "runs/a").read_bytes() == (live / "runs/a").read_bytes() == b"current"


def test_freeze_rechecks_volume_after_object_checks(tmp_path, monkeypatch):
    files = tmp_path / "volume"
    files.mkdir()
    instance = str(uuid4())
    (files / "database-authority.json").write_text(json.dumps({
        "schema": "sim-platform-database-root.v1", "instance_id": instance,
    }))
    written = []

    class Domain:
        transaction = nullcontext

        def execute(self, query):
            if isinstance(query, str) and "FROM domain_authority" in query:
                return Mock(fetchone=lambda: ("ACTIVE", instance, None, None))
            if isinstance(query, str) and query.startswith("UPDATE domain_authority"):
                written.append(query)
            return Mock(fetchone=lambda: None)

    monkeypatch.setattr(reverse, "connect", lambda _: nullcontext(Domain()))
    monkeypatch.setattr(reverse, "require_schema", lambda _: None)
    monkeypatch.setattr(reverse, "require_recoverable_inventory", lambda _: (files / MARKER).touch())
    with pytest.raises(ValueError, match="frozen"):
        reverse.freeze_target(None, files)
    assert not written
    (files / MARKER).unlink()
    monkeypatch.setattr(reverse, "require_recoverable_inventory", lambda _: None)
    reverse.freeze_target(None, files)
    assert len(written) == 1 and "FROZEN" in written[0]


@pytest.mark.parametrize("prior", ["work", "events", "both"])
def test_reverse_preserves_business_history_without_worker_tasks(tmp_path, monkeypatch, prior):
    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    source.mkdir()
    with frozen_database(source, vault, live, monkeypatch) as (db, _):
        # A queued plan can expire before any worker is dispatched. Also reject
        # incomplete ledgers instead of assuming the other table is populated.
        if prior != "events":
            db.execute("INSERT INTO business_work VALUES(1,'EXPIRED')")
        if prior != "work":
            db.execute("INSERT INTO business_events VALUES(1,'QUEUED'),(1,'EXPIRED')")
        with pytest.raises(ValueError, match="business.*PostgreSQL"):
            reverse.reverse(None, vault, live, out)
        assert not out.exists()
        assert db.execute("SELECT state FROM domain_authority").fetchone() == ("FROZEN",)
        assert db.execute("SELECT count(*) FROM business_work").fetchone() == (int(prior != "events"),)
        assert db.execute("SELECT count(*) FROM business_events").fetchone() == (0 if prior == "work" else 2,)


def test_reverse_never_replaces_a_concurrent_empty_destination(tmp_path, monkeypatch):
    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    source.mkdir()
    with frozen_database(source, vault, live, monkeypatch) as (db, _):
        monkeypatch.setattr(reverse, "preserve", lambda *_: out.mkdir())
        with pytest.raises(FileExistsError):
            reverse.reverse(None, vault, live, out)
        assert out.is_dir() and not list(out.iterdir()) and not list(tmp_path.glob(".domain-restore-*"))
        assert db.execute("SELECT state FROM domain_authority").fetchone() == ("FROZEN",)


@pytest.mark.parametrize("fault", ["added", "removed", "replaced", "late-copy", "copy-readback", "interrupted"])
def test_reverse_failure_never_publishes_incomplete_files(tmp_path, monkeypatch, fault):
    from local_platform.migration import files

    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    source.mkdir()
    with frozen_database(source, vault, live, monkeypatch) as (db, _):
        (live / "runs").mkdir()
        member = live / "runs/log"
        member.write_bytes(b"prior")
        original_digest, preserve = files.stream_digest, reverse.preserve

        def measure(path, sink=None):
            if path == member and fault == "interrupted":
                sink.write(b"partial")
                raise OSError("transfer interrupted")
            if path.name == "log" and path != member and fault == "copy-readback":
                path.write_bytes(b"other")
            return original_digest(path, sink)

        def change(vault, root, manifest):
            result = preserve(vault, root, manifest)
            if fault == "added":
                member.with_name("late").touch()
            elif fault == "removed":
                member.rename(tmp_path / "held")
            elif fault == "replaced":
                member.rename(tmp_path / "held")
                member.write_bytes(b"prior")
            elif fault == "late-copy":
                # Same-length writes on the same filesystem clock tick need a byte check.
                target = root / "runs/log"
                stamp, lstat = target.lstat(), Path.lstat
                target.write_bytes(b"other")
                patch.setattr(Path, "lstat", lambda p: stamp if p == target else lstat(p))
            return result

        with monkeypatch.context() as patch:
            patch.setattr(files, "stream_digest", measure)
            patch.setattr(reverse, "preserve", change)
            with pytest.raises((OSError, ValueError), match="changed|Missing restored|interrupted|readback"):
                reverse.reverse(None, vault, live, out)
        assert not out.exists() and not list(tmp_path.glob(".domain-restore-*"))
        assert db.execute("SELECT state FROM domain_authority").fetchone() == ("FROZEN",)
        if fault == "removed":
            (tmp_path / "held").rename(member)
        reverse.reverse(None, vault, live, out)
        assert (out / "runs/log").read_bytes() == member.read_bytes() == b"prior"
        assert not (out / "runs/log").samefile(member)


def bind_historical_file(db, source_id, row, *, visible=True, checksum=None):
    path = row["path"]
    db.execute("INSERT INTO artifact_uploads VALUES('default',?,1)", (path,))
    db.execute("INSERT INTO historical_artifact_refs VALUES(?,?,'default',?,1,?,'content')",
               (source_id, path, path, row["sha256"]))
    if visible:
        db.execute("INSERT INTO retained_domain_files VALUES('default',?,?,?,?,1,'content')",
                   (path, checksum or row["sha256"], row["bytes"], path))


@pytest.mark.parametrize("member", [
    "result", "recording", "resource", "log", "candidates", "episode",
    "model", "model-manifest", "attempt", "attempt-manifest",
])
@pytest.mark.parametrize("fault", ["missing", "content", "binding", "revision"])
def test_reverse_checks_imported_run_resource_and_generation_files(tmp_path, monkeypatch, member, fault):
    from local_platform.migration import files

    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    blob = b"<mujoco/>"
    members = {
        "model": ("models/stable/cluster-qualification.json", b'{"proof":1}'),
        "model-manifest": ("models/stable/manifest.json", b'{"model":1}'),
        "attempt": ("models/stable/qualifications/retry/cluster-qualification.json", b'{"proof":2}'),
        "attempt-manifest": ("models/stable/qualifications/retry/manifest.json", b'{"model":2}'),
        "result": ("runs/kept/result.json", b'{"score":1}'),
        "recording": ("runs/kept/native/case/clip.mp4", b"video"),
        "resource": ("resources/blobs/" + sha256(blob).hexdigest(), blob),
        "log": ("generation/outputs/gen-old/logs.jsonl", b'{"cursor":1,"message":"old"}\n'),
        "candidates": ("generation/outputs/gen-old/candidates.json", b'[{"index":0,"status":"accepted"}]'),
        "episode": ("generation/outputs/gen-old/episodes/candidate-000000.npz", b"array"),
    }
    for path, content in members.values():
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        (source / path).write_bytes(content)
    path, content = members[member]
    with frozen_database(source, vault, live, monkeypatch) as (db, manifest):
        for row in manifest["files"]:
            bind_historical_file(db, manifest["source_id"], row)
        db.execute("SAVEPOINT fault")
        if fault == "missing":
            (live / path).unlink()
        elif fault == "content":
            (live / path).write_bytes(b"x" * len(content))
        elif fault == "binding":
            db.execute("DELETE FROM retained_domain_files WHERE path=?", (path,))
        else:
            db.execute("UPDATE retained_domain_files SET revision=2 WHERE path=?", (path,))
        with pytest.raises(ValueError, match="retained"):
            reverse.reverse(None, vault, live, out)
        assert not out.exists() and not list(tmp_path.glob(".domain-restore-*"))
        assert db.execute("SELECT state FROM domain_authority").fetchone() == ("FROZEN",)
        db.execute("ROLLBACK TO fault")
        (live / path).write_bytes(content)
        measured = Mock(wraps=files.stream_digest)
        monkeypatch.setattr(files, "stream_digest", measured)
        reverse.reverse(None, vault, live, out)
    for name, expected in members.values():
        assert (out / name).read_bytes() == expected
        assert sum(call.args[0] == live / name for call in measured.call_args_list) == 1


def test_reverse_keeps_unbound_model_files_and_unrelated_manifests_current(tmp_path, monkeypatch):
    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    proof = "models/legacy/cluster-qualification.json"
    other = "models/unqualified/manifest.json"
    later = "models/legacy/qualifications/new/cluster-qualification.json"
    for name in (proof, other):
        (source / name).parent.mkdir(parents=True)
        (source / name).write_bytes(b"prior")
    with frozen_database(source, vault, live, monkeypatch) as (db, manifest):
        bind_historical_file(db, manifest["source_id"], next(r for r in manifest["files"] if r["path"] == other))
        (live / later).parent.mkdir(parents=True)
        for name in (proof, other, later):
            (live / name).write_bytes(b"later")
        reverse.reverse(None, vault, live, out)
    for name in (proof, other, later):
        assert (out / name).read_bytes() == b"later"


def test_reverse_restores_log_cursor_and_completed_candidates_for_retry(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    from local_platform.data_assets.dataset import read_episode, write_episode
    from local_platform.generation_control.service import GenerationService
    from tests.generation.test_generation_dataset import episode

    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    recipe = {"id": "unit-script", "method": "SCRIPT_PLANNER", "available": True,
              "identity_sha256": "unit", "execution": {"python": sys.executable}}
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "sqlite")
    # Keep dispatch stopped. A cancelled job has one complete candidate to inherit.
    with closing(GenerationService(SimpleNamespace(directory=source), lambda: [recipe])) as generation:
        plan = generation.create_plan({"recipe_id": recipe["id"], "target_episodes": 2})
        job = generation.submit(plan["id"])["id"]
        path = write_episode(generation._job_dir(job), "candidate-000000", *episode())
        report = generation._candidate(job, {"candidate_id": "candidate-000000", "index": 0,
                                             "seed": 42, "status": "accepted", "episode_path": path})
        generation.cancel(job)
        logs = generation.logs(job, cursor=1)
        assert logs["cursor"] == 2
    with frozen_database(source, vault, live, monkeypatch) as (db, manifest):
        importer.copy_files(db, vault, manifest)
        for row in manifest["files"]:
            bind_historical_file(db, manifest["source_id"], row)
        reverse.reverse(None, vault, live, out)
    with closing(GenerationService(SimpleNamespace(directory=out), lambda: [recipe])) as reader:
        assert reader.logs(job, cursor=1) == logs
        retry = reader.retry(job)
        assert retry["accepted_episodes"] == 1 and reader._candidates(retry["id"]) == [report]
        metadata, _ = read_episode(reader._job_dir(retry["id"]), path)
        assert metadata["candidate_id"] == report["candidate_id"]


def mirror_tables(monkeypatch, schema, *tables):
    """Supply frozen rows through the same cursors used to copy and verify them."""
    from local_platform.migration.tables import DomainTable

    class Mirror(DomainTable):
        def target_query(self):
            return self.source_query()

    definitions = [Mirror(schema, name, tuple((column, "text") for column in columns), ("id",), False)
                   for name, columns in tables]
    monkeypatch.setattr(reverse, "domain_tables",
                        lambda source, target, domain, **kwargs: (definitions if domain == schema else [], []))


@pytest.mark.parametrize("fault", ["missing", "content", "unchecked-content"])
def test_reverse_checks_uploads_added_after_cutover(tmp_path, monkeypatch, fault):
    from local_platform.migration import files

    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    database = Path("resources/resources.sqlite3")
    (source / database.parent).mkdir(parents=True)
    schema = """
        CREATE TABLE versions(id TEXT PRIMARY KEY, document TEXT);
        CREATE TABLE resource_file_checks(id TEXT PRIMARY KEY, version_id TEXT REFERENCES versions(id), document TEXT);
    """
    with closing(sqlite3.connect(source / database)) as before:
        before.executescript(schema)
    mirror_tables(monkeypatch, "sim_resources", ("versions", ("id", "document")),
                  ("resource_file_checks", ("id", "version_id", "document")))
    content = b"<mujoco/>"
    digest = sha256(content).hexdigest()
    blob = Path("resources/blobs") / digest
    with frozen_database(source, vault, live, monkeypatch) as (db, _):
        db.executescript(schema)
        for version, checksum in (("uploaded", digest), ("pending", "a" * 64)):
            declaration = {"data": {"files": [{"sha256": checksum, "size_bytes": len(content)}]}}
            db.execute("INSERT INTO versions VALUES(?,?)", (version, json.dumps(declaration)))
        if fault != "unchecked-content":
            # A later failure does not erase the evidence of an earlier upload.
            for check in ("passed", "failed"):
                db.execute("INSERT INTO resource_file_checks VALUES(?, 'uploaded', ?)",
                           (check, json.dumps({"integrity": check})))
        (live / blob.parent).mkdir(parents=True)
        if fault != "missing":
            (live / blob).write_bytes(b"x" * len(content))
        with pytest.raises(ValueError, match="resources/blobs"):
            reverse.reverse(None, vault, live, out)
        assert not out.exists() and not list(tmp_path.glob(".domain-restore-*"))
        (live / blob).write_bytes(content)
        measured = Mock(wraps=files.stream_digest)
        monkeypatch.setattr(files, "stream_digest", measured)
        reverse.reverse(None, vault, live, out)
    assert (out / blob).read_bytes() == content
    assert sum(call.args[0] == live / blob for call in measured.call_args_list) == 1
    with closing(sqlite3.connect(out / database)) as recovered:
        assert recovered.execute("SELECT id FROM versions ORDER BY id").fetchall() == [("pending",), ("uploaded",)]


def test_reverse_skips_stale_files_only_for_deleted_runs(tmp_path, monkeypatch):
    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    for run in ("old", "older"):
        folder = source / "runs" / run
        folder.mkdir(parents=True)
        (folder / "result.json").write_bytes(b"{}")
    with closing(sqlite3.connect(source / "platform.sqlite3")) as before, before:
        before.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, status TEXT)")
        before.execute("INSERT INTO runs VALUES('old','failed'),('older','succeeded')")

    mirror_tables(monkeypatch, "sim_runs", ("runs", ("id", "status")))
    with frozen_database(source, vault, live, monkeypatch) as (db, manifest):
        db.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, status TEXT)")
        db.execute("INSERT INTO runs VALUES('older','succeeded')")
        for row in manifest["files"]:
            bind_historical_file(db, manifest["source_id"], row)
        (live / "runs/old/other").write_bytes(b"stale")
        (live / "runs/readable.log").write_bytes(b"unbound")
        reverse.reverse(None, vault, live, out)
    with closing(sqlite3.connect(out / "platform.sqlite3")) as recovered:
        assert recovered.execute("SELECT id FROM runs").fetchall() == [("older",)]
    assert (live / "runs/old/result.json").is_file() and not (out / "runs/old").exists()
    assert (out / "runs/older/result.json").read_bytes() == b"{}"
    assert (out / "runs/readable.log").read_bytes() == b"unbound"


@pytest.mark.parametrize("fault", ["missing", "changed", "before-upload", "no-binding", "rebound", "revision"])
def test_reverse_retains_immutable_native_records_and_current_index(tmp_path, monkeypatch, fault):
    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    records = Path("generation/native-validation-records")
    record = records / "old.json"
    index = Path("generation/native-validations/recipe.json")
    gap = index.with_name("other.json")
    old = b'{"job_id":"old","score":1}'
    for name, payload in ((record, old), (index, b'{"job_id":"old"}'), (gap, b'{"job_id":"absent"}')):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_bytes(payload)
    with frozen_database(source, vault, live, monkeypatch) as (db, manifest):
        if fault != "before-upload":
            for row in manifest["files"]:
                bind_historical_file(db, manifest["source_id"], row)
        # A later job advances the recipe pointer, keeping the first job's record intact.
        (live / index).write_bytes(b'{"job_id":"new"}')
        (live / records / "new.json").write_bytes(b'{"job_id":"new","score":2}')
        (live / "runs").mkdir()
        (live / "runs/log").write_bytes(b"after cutover")
        db.execute("SAVEPOINT fault")
        if fault == "missing":
            (live / record).unlink()
        elif fault == "no-binding":
            db.execute("DELETE FROM retained_domain_files WHERE path=?", (str(record),))
        elif fault == "revision":
            db.execute("UPDATE retained_domain_files SET revision=2 WHERE path=?", (str(record),))
        else:
            changed = old.replace(b'1', b'0')
            (live / record).write_bytes(changed)
            if fault == "rebound":
                db.execute("UPDATE retained_domain_files SET sha256=? WHERE path=?",
                           (sha256(changed).hexdigest(), str(record)))
        with pytest.raises(ValueError, match="retained"):
            reverse.reverse(None, vault, live, out)
        assert not out.exists() and not list(tmp_path.glob(".domain-restore-*"))
        assert db.execute("SELECT state FROM domain_authority").fetchone() == ("FROZEN",)
        db.execute("ROLLBACK TO fault")
        (live / record).write_bytes(old)
        reverse.reverse(None, vault, live, out)
    assert (out / record).read_bytes() == old
    for name in (index, gap, records / "new.json", "runs/log"):
        assert (out / name).read_bytes() == (live / name).read_bytes()
    assert not (out / records / "absent.json").exists()


@pytest.mark.parametrize("change", ["missing", "content", "index", "dataset", "deleted", "override", "unpublished"])
def test_legacy_readback_respects_current_published_datasets_and_exports(tmp_path, monkeypatch, change):
    from local_platform.data_assets.dataset import DATASET_SCHEMA, read_manifest
    from local_platform.generation.exports import DatasetExportMixin
    from local_platform.migration import files
    from local_platform.native.content import digest

    source, vault, live, out = [tmp_path / p for p in ("source", "vault", "live", "out")]
    dataset = {"schema_version": DATASET_SCHEMA, "id": "ds", "episodes": [], "accepted_episodes": 0, "status": "READY"}
    dataset["sha256"] = digest(dataset)
    export_id = "export-" + "a" * 32
    prefix = "generation/exports/" + export_id
    archive, index, data = prefix + ".hdf5", prefix + ".json", "datasets/ds/manifest.json"
    metadata = {"id": export_id, "dataset_id": "ds", "format": "native_hdf5", "size_bytes": 3}
    members = [(archive, b"old"), (index, json.dumps(metadata).encode()), (data, json.dumps(dataset).encode())]
    for name, payload in members:
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_bytes(payload)
    with frozen_database(source, vault, live, monkeypatch) as (db, manifest):
        if change == "deleted":
            receipt = b'{"status":"deleted","data_removed":false}'
            db.execute("INSERT INTO domain_documents VALUES('dataset-deletions','ds.json',?,?)",
                       (receipt, sha256(receipt).hexdigest()))
        for row in manifest["files"] if change != "unpublished" else []:
            path = row["path"]
            checksum = sha256(b"new").hexdigest() if change == "override" and path == archive else row["sha256"]
            bind_historical_file(db, manifest["source_id"], row, visible=path != data or change != "deleted",
                                 checksum=checksum)
        if change in {"missing", "index", "dataset"}:
            (live / {"missing": archive, "index": index, "dataset": data}[change]).unlink()
        elif change in {"content", "override", "unpublished"}:
            (live / archive).write_bytes(b"new")
        if change in {"missing", "content", "index", "dataset"}:
            with pytest.raises(ValueError, match="retained"):
                reverse.reverse(None, vault, live, out)
            assert not out.exists()
            return
        measured = Mock(wraps=files.stream_digest)
        monkeypatch.setattr(files, "stream_digest", measured)
        reverse.reverse(None, vault, live, out)
        assert sum(call.args[0] == live / archive for call in measured.call_args_list) == 1
        if change == "deleted":
            assert all(call.args[0] != live / data for call in measured.call_args_list)
        assert sum(call.args[0].name == export_id + ".hdf5" and call.args[0] != live / archive
                   for call in measured.call_args_list) == 1
    reader = DatasetExportMixin()
    reader.root = out / "generation"
    delivered, report = reader.training_export(export_id)
    assert report == metadata and delivered.read_bytes() == (b"old" if change == "deleted" else b"new")
    if change == "deleted":
        assert (live / data).is_file() and not (out / "datasets/ds").exists()
        assert (reader.root / "dataset-deletions/ds.json").read_bytes() == receipt
    else:
        assert read_manifest(out / "datasets/ds") == dataset
