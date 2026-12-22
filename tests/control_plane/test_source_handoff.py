"""Exercise the offline source lock against independent target transactions."""

from contextlib import closing, contextmanager, nullcontext
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.migration import __main__ as cli, handoff, importer
from local_platform.migration.materialize import materialize, require_instance
from local_platform.migration.snapshot import capture
from local_platform.persistence import freeze, postgres


class Target:
    def __init__(self, manifest):
        self.state = "VERIFIED"
        self.source = manifest["source_id"]
        self.digest = manifest["sha256"]
        self.artifacts = [(r["path"], r["sha256"], r["bytes"]) for r in manifest["files"] if r["kind"] == "artifact"]
        self.instance = str(uuid4())
        self.before_commit = None
        self.ledger = None

    @contextmanager
    def transaction(self):
        before = self.state
        try:
            yield
            if self.before_commit:
                self.before_commit()
        except BaseException:
            self.state = before
            raise

    def execute(self, statement, params=()):
        if statement.startswith("SELECT pg_advisory"):
            return
        if statement.startswith("SELECT 1 "):
            return self.ledger.execute(statement) if self.ledger else Mock(fetchone=lambda: None)
        if "FROM historical_files" in statement:
            assert "kind='artifact'" in statement and params == (self.source,)
            return iter(self.artifacts)
        if "FOR UPDATE" in statement:
            if "instance_id" not in statement:
                assert statement.startswith("SELECT state,source_id::text,snapshot_sha256 FROM domain_authority")
                return Mock(fetchone=lambda: (self.state, self.source, self.digest))
            assert "SELECT state,source_id::text,snapshot_sha256,instance_id::text" in statement
            return Mock(fetchone=lambda: (self.state, self.source, self.digest, self.instance))
        if statement.startswith("SELECT state,instance_id::text"):
            return Mock(fetchone=lambda: (self.state, self.instance, self.source, self.digest))
        assert statement.startswith("UPDATE domain_authority SET state=")
        self.state = statement.split("'")[1]


@pytest.fixture
def offline_targets(monkeypatch):
    for module in (postgres, importer):
        monkeypatch.setattr(module, "connect", lambda target: nullcontext(target))
        monkeypatch.setattr(module, "require_schema", lambda *args, **kwargs: None)
    monkeypatch.delenv("SIM_PLATFORM_DOMAIN_BACKEND", raising=False)


@pytest.fixture
def pair(tmp_path, monkeypatch, offline_targets):
    source, vault, live, spare = [tmp_path / k for k in ("source", "vault", "live", "spare")]
    source.mkdir()
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    (source / "runs").mkdir()
    for name in ("a", "b"):
        (source / "runs" / name).write_bytes(b"sealed")
    manifest = capture(source, vault)
    for files in (live, spare):
        materialize(vault, files)
    a, b = Target(manifest), Target(manifest)
    monkeypatch.setattr(postgres, "credential_path", lambda: a)
    return SimpleNamespace(a=a, b=b, source=source, vault=vault, live=live, spare=spare,
                           marker=source / freeze.MARKER, selection={"source": source, "source_id": a.source, "vault": vault})


@pytest.mark.parametrize("operation", [
    "hydrate", "activate-origin", "activate-files", "activate-vault", "abort-source", "abort-vault",
    "import", "freeze", "reverse-files", "reverse-vault",
])
def test_offline_commands_never_resolve_away_a_selected_directory_link(pair, operation, tmp_path, monkeypatch):
    from local_platform.migration import reverse

    folders = {"files": pair.live, "vault": pair.vault, "origin": pair.source}
    for name, root in folders.items():
        (tmp_path / ("alias-" + name)).symlink_to(root, target_is_directory=True)
    origin, files, vault = [tmp_path / ("alias-" + name) for name in ("origin", "files", "vault")]
    monkeypatch.setattr(reverse, "connect", Mock(side_effect=AssertionError("unexpected recovery connection")))
    output = tmp_path / "unused"
    before = pair.marker.read_bytes()
    with pytest.raises(ValueError, match="not ordinary"):
        if operation == "hydrate":
            materialize(vault, output)
        elif operation == "import":
            importer.import_snapshot(pair.a, vault)
        elif operation == "freeze":
            reverse.freeze_target(None, files)
        elif operation.startswith("activate-"):
            importer.activate(pair.a, source_id=pair.a.source,
                              vault=vault if operation == "activate-vault" else pair.vault,
                              source=origin if operation == "activate-origin" else pair.source,
                              current_files=files if operation == "activate-files" else pair.live)
        elif operation.startswith("abort-"):
            importer.abort_before_activation(pair.a, origin if operation == "abort-source" else pair.source,
                                             vault if operation == "abort-vault" else pair.vault)
        else:
            reverse.reverse(None, vault if operation == "reverse-vault" else pair.vault,
                            files if operation == "reverse-files" else pair.live, output)
    assert not output.exists() and pair.marker.read_bytes() == before and pair.a.state == "VERIFIED"


@pytest.mark.parametrize("fault", ["missing", "extra", "short", "same-size", "link", "hardlink", "database"])
def test_activation_requires_the_exact_hydrated_artifacts_before_selection(pair, fault):
    marker = pair.marker.read_bytes()
    member = pair.live / "runs/a"
    if fault == "missing":
        member.unlink()
    elif fault == "extra":
        member.with_name("extra").write_bytes(b"sealed")
    elif fault == "short":
        member.write_bytes(b"short")
    elif fault == "same-size":
        previous = member.stat()
        member.write_bytes(b"forged")
        os.utime(member, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    elif fault in {"link", "hardlink"}:
        member.unlink()
        if fault == "link":
            member.symlink_to(pair.spare / "runs/a")
        else:
            member.hardlink_to(pair.spare / "runs/a")
    else:
        pair.a.artifacts[0] = ("runs/a", "0" * 64, 6)
    with pytest.raises(ValueError, match="artifact"):
        importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.a.state == "VERIFIED" and pair.marker.read_bytes() == marker
    assert not (pair.live / "migration-handoff.json").exists()
    assert not (pair.live / "database-authority.json").exists()


def test_activation_rejects_a_symlink_above_a_nested_file_root(pair):
    (pair.spare / "resources/blobs").mkdir(parents=True)
    (pair.live / "resources").symlink_to(pair.spare / "resources", target_is_directory=True)
    with pytest.raises(ValueError, match="not ordinary"):
        importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.a.state == "VERIFIED" and not (pair.live / "migration-handoff.json").exists()


def test_interrupted_activation_rechecks_selected_files_before_commit(pair):
    pair.a.before_commit = Mock(side_effect=OSError("disconnect"))
    with pytest.raises(OSError, match="disconnect"):
        importer.activate(pair.a, current_files=pair.live, **pair.selection)
    pair.a.before_commit = None
    marker = pair.marker.read_bytes()
    member = pair.live / "runs/b"
    member.write_bytes(b"forged")
    with pytest.raises(ValueError, match="artifact"):
        importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.a.state == "VERIFIED" and pair.marker.read_bytes() == marker
    member.write_bytes(b"sealed")
    importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.a.state == "ACTIVE" and pair.marker.read_bytes() == marker


def test_abort_of_another_verified_target_cannot_release_sqlite(pair, monkeypatch):
    def check_lock():
        for root in (pair.source, pair.live):
            with pytest.raises(BlockingIOError), freeze.legacy_ownership(root):
                pytest.fail("commit requires both root locks")

    pair.a.before_commit = check_lock
    importer.activate(pair.a, current_files=pair.live, **pair.selection)
    marker = pair.marker.read_bytes()
    with pytest.raises(ValueError, match="another target"):
        importer.abort_before_activation(pair.b, pair.source, pair.vault)
    with pytest.raises(ValueError, match="another target"):
        importer.activate(pair.b, current_files=pair.spare, **pair.selection)
    with pytest.raises(RuntimeError, match="no matching"):
        importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.marker.read_bytes() == marker and (pair.a.state, pair.b.state) == ("ACTIVE", "VERIFIED")
    with pytest.raises(RuntimeError, match="frozen"), freeze.claim_application_root(pair.source):
        pytest.fail("legacy writes must stay closed")
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(pair.source.parent / "mock-credential"))
    with freeze.claim_application_root(pair.live):
        require_instance(pair.live, pair.a.instance)
    with pytest.raises(RuntimeError, match="authority binding"), freeze.claim_application_root(pair.spare):
        pytest.fail("an unselected root was opened")
    assert not (pair.spare / "database-authority.json").exists()


def test_aborted_or_stale_sources_cannot_activate_another_copy(pair):
    report = importer.abort_before_activation(pair.b, pair.source, pair.vault)
    assert pair.b.state == "ABORTED" and not pair.marker.exists()
    assert importer.abort_before_activation(pair.b, pair.source, pair.vault) == report
    with pytest.raises(ValueError, match="ordinary migration"):
        importer.activate(pair.a, current_files=pair.live, **pair.selection)
    with freeze.claim_application_root(pair.source):
        assert not (pair.live / "database-authority.json").exists()
    capture(pair.source, pair.source.parent / "fresh")
    with pytest.raises(ValueError, match="identities differ"):
        importer.abort_before_activation(pair.b, pair.source, pair.vault)
    assert pair.marker.exists()


@pytest.mark.parametrize("after", ["migration-handoff.json", freeze.MARKER, "database-authority.json"])
@pytest.mark.parametrize("side", ["source", "live"])
def test_moved_root_between_publications_never_activates_a_replacement(pair, monkeypatch, tmp_path, after, side):
    root = getattr(pair, side)
    moved = tmp_path / "moved"
    publish = handoff.publish

    def exchange(path, value, *args, **kwargs):
        publish(path, value, *args, **kwargs)
        if path.name == after:
            root.rename(moved)
            root.mkdir()

    with monkeypatch.context() as patch:
        patch.setattr(handoff, "publish", exchange)
        with pytest.raises(ValueError):
            importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.a.state == "VERIFIED" and not list(root.iterdir())
    root.rmdir()
    moved.rename(root)
    assert pair.marker.is_file()
    importer.activate(pair.a, current_files=pair.live, **pair.selection)
    with pytest.raises(ValueError, match="another target"):
        importer.activate(pair.b, current_files=pair.spare, **pair.selection)
    assert pair.a.state == "ACTIVE" and pair.b.state == "VERIFIED"


@pytest.mark.parametrize("name,call", [(freeze.MARKER, "replace"), ("database-authority.json", "link")])
def test_handoff_writes_are_bound_to_the_open_directory(pair, monkeypatch, tmp_path, name, call):
    root = pair.source if name == freeze.MARKER else pair.live
    moved = tmp_path / "old"
    operation = getattr(os, call)

    def exchange(src, dst, **kwargs):
        if Path(dst).name == name:
            root.rename(moved)
            root.mkdir()
        return operation(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, call, exchange)
        with pytest.raises(ValueError, match="root or ownership"):
            importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.a.state == "VERIFIED" and not list(root.iterdir())
    assert (moved / name).is_file()
    root.rmdir()
    moved.rename(root)
    with pytest.raises(ValueError, match="another target"):
        importer.activate(pair.b, current_files=pair.spare, **pair.selection)
    importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.a.state == "ACTIVE" and pair.b.state == "VERIFIED"


@pytest.mark.parametrize("file", ["migration-handoff.json", "database-authority.json"])
def test_activation_does_not_overwrite_a_concurrent_claim(pair, monkeypatch, file):
    publish = handoff.publish

    def intercept(path, value, verify):
        if path.name == file:
            path.write_bytes(b"other")
        publish(path, value, verify)

    monkeypatch.setattr(handoff, "publish", intercept)
    with pytest.raises(FileExistsError):
        importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.a.state == "VERIFIED" and (pair.live / file).read_bytes() == b"other"


@pytest.mark.parametrize("step", ["migration-handoff.json", freeze.MARKER, "database-authority.json", "commit"])
@pytest.mark.parametrize("abort", [False, True])
def test_pending_cutover_can_resume_or_abort_after_each_durable_write(pair, monkeypatch, step, abort):
    write = handoff.publish

    def interrupt(path, value, verify):
        write(path, value, verify)
        if path.name == step:
            raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(handoff, "publish", interrupt)
        if step == "commit":
            patch.setattr(pair.a, "before_commit", Mock(side_effect=OSError("interrupted")))
        with pytest.raises(OSError, match="interrupted"):
            importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.a.state == "VERIFIED" and pair.marker.is_file()
    if step != "migration-handoff.json":
        with pytest.raises(ValueError, match="originally selected"):
            importer.activate(pair.a, current_files=pair.spare, **pair.selection)
        with pytest.raises(ValueError, match="another target"):
            importer.abort_before_activation(pair.b, pair.source, pair.vault)
        assert not (pair.spare / "database-authority.json").exists()
    if abort:
        importer.abort_before_activation(pair.a, pair.source, pair.vault)
        assert pair.a.state == "ABORTED" and not pair.marker.exists()
        with freeze.claim_application_root(pair.source):
            pass
    else:
        importer.activate(pair.a, current_files=pair.live, **pair.selection)
        assert pair.marker.is_file() and pair.a.state == "ACTIVE"
        require_instance(pair.live, pair.a.instance)


@pytest.mark.parametrize("invalid", ["first", "legacy", "linked", "target", "digest", "ticket"])
def test_uncertain_or_mismatched_selection_cannot_open_either_writer(pair, invalid):
    if invalid == "first":
        pair.marker.write_text("[]")
    if invalid == "legacy":
        pair.marker.write_text(json.dumps({"schema": "sim-platform-frozen-source.v1", "source_id": pair.a.source}))
    if invalid == "linked":
        saved = pair.marker.rename(pair.marker.with_suffix(".bak"))
        pair.marker.symlink_to(saved)
    if invalid == "target":
        (pair.live / "database-authority.json").write_text("{}")
    if invalid == "digest":
        pair.a.digest = "f" * 64
    if invalid == "ticket":
        (pair.live / "migration-handoff.json").write_text("{}")
    with pytest.raises(ValueError):
        importer.activate(pair.a, current_files=pair.live, **pair.selection)
    if invalid in {"first", "legacy", "linked"}:
        with pytest.raises(ValueError):
            importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.marker.exists() and pair.a.state == "VERIFIED"


@pytest.mark.parametrize("state", ["IMPORTING", "VERIFIED", "ABORTED"])
@pytest.mark.parametrize("failure", ["missing", "link", "bound", "ticket", "hydrated"])
def test_abort_rejects_an_invalid_source_even_after_an_interrupted_commit(pair, state, failure):
    pair.a.state = state
    original = pair.marker.read_bytes()
    database = pair.source / "platform.sqlite3"
    if failure in {"link", "missing"}:
        saved = database.rename(pair.source / "saved")
        if failure == "link":
            database.symlink_to(saved)
    else:
        name = {"bound": "database-authority.json", "ticket": "migration-handoff.json",
                "hydrated": "migration-file-source.json"}[failure]
        (pair.source / name).write_bytes(b"{}")
    with pytest.raises(ValueError, match="run database|PostgreSQL"):
        importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.a.state == state and pair.marker.read_bytes() == original


@pytest.mark.parametrize("failure", ["source", "freeze", "target", "lock"])
def test_abort_rechecks_the_marker_and_root_after_database_commit(pair, failure):
    def concurrent_change():
        if failure == "source":
            database = pair.source / "platform.sqlite3"
            database.rename(pair.source / "saved")
        elif failure == "lock":
            (pair.source / freeze.OWNER).rename(pair.source / "prior")
        else:
            changed = json.loads(pair.marker.read_bytes())
            if failure == "freeze":
                changed["source_id"] = str(uuid4())
            else:
                changed["target"] = {"snapshot_sha256": pair.a.digest, "instance_id": pair.a.instance,
                                     "file_id": str(uuid4())}
            pair.marker.write_text(json.dumps(changed))

    pair.a.before_commit = concurrent_change
    message = "ownership lock changed" if failure == "lock" else "run database|identities differ|selection changed"
    with pytest.raises(ValueError, match=message):
        importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.a.state == "ABORTED" and pair.marker.is_file()


@pytest.fixture
def sealed_databases(tmp_path, offline_targets):
    source, vault = tmp_path / "source", tmp_path / "vault"
    paths = {"runs": source / "platform.sqlite3", "resources": source / "resources/resources.sqlite3",
             "capacity": source / "execution-capacity.sqlite3", "cluster": source / "cluster-attempts.sqlite3"}
    paths["resources"].parent.mkdir(parents=True)
    for name, path in paths.items():
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA user_version=1")
            if name == "resources":
                db.execute("CREATE TABLE versions(id TEXT PRIMARY KEY, value BLOB)")
                db.execute("INSERT INTO versions VALUES('b',X'00'),('a',X'01')")
            elif name == "cluster":
                db.execute("CREATE TABLE attempts(id TEXT PRIMARY KEY, value TEXT, pid INTEGER)")
                db.execute("INSERT INTO attempts VALUES('b','old',1),('a','old',2)")
    (source / "runs").mkdir()
    (source / "runs/log").write_bytes(b"artifact")
    manifest = capture(source, vault)
    return SimpleNamespace(source=source, vault=vault, paths=paths, marker=source / freeze.MARKER,
                           target=Target(manifest), manifest=manifest)


@pytest.mark.parametrize("at_commit", [False, True])
@pytest.mark.parametrize("state,member,fault", [
    ("EMPTY", "runs", "truncate"), ("IMPORTING", "resources", "missing"),
    ("VERIFIED", "runs", "corrupt"), ("VERIFIED", "resources", "missing-table"),
    ("VERIFIED", "resources", "link"), ("VERIFIED", "resources", "parent-link"),
    ("VERIFIED", "resources", "hardlink"),
    ("VERIFIED", "resources", "content"), ("ABORTED", "resources", "ordinal"),
    ("EMPTY", "cluster", "missing"), ("ABORTED", "cluster", "content"),
    ("IMPORTING", "cluster", "journal-link"), ("VERIFIED", "capacity", "truncate"),
])
def test_abort_keeps_all_sealed_databases_frozen_on_damage(sealed_databases, at_commit, state, member, fault):
    site = sealed_databases
    marker, path = site.marker.read_bytes(), site.paths[member]
    target = site.target
    target.state = state
    if state == "EMPTY":
        target.source = target.digest = None

    def damage():
        if fault == "truncate":
            path.write_bytes(b"")
        elif fault == "corrupt":
            path.write_bytes(b"invalid" * 512)
        elif fault == "missing":
            path.rename(path.with_suffix(".saved"))
        elif fault == "hardlink":
            path.with_suffix(".saved").hardlink_to(path)
        elif fault in {"link", "parent-link"}:
            location = path if fault == "link" else path.parent
            saved = location.rename(location.with_suffix(".saved"))
            location.symlink_to(saved)
        elif fault == "journal-link":
            path.with_name(path.name + "-wal").symlink_to(path.with_suffix(".missing"))
        else:
            size = path.stat().st_size
            with closing(sqlite3.connect(path)) as db, db:
                if member == "cluster":
                    db.execute("UPDATE attempts SET value='new'")
                elif fault == "missing-table":
                    db.execute("DROP TABLE versions")
                elif fault == "ordinal":
                    db.execute("UPDATE versions SET rowid=rowid+10")
                else:
                    db.execute("UPDATE versions SET value=X'ff'")
            assert path.stat().st_size == size

    if at_commit:
        target.before_commit = damage
    else:
        damage()
    with pytest.raises(ValueError):
        importer.abort_before_activation(target, site.source, site.vault, unimported=state == "EMPTY")
    assert target.state == ("ABORTED" if at_commit and state != "EMPTY" else state)
    assert site.marker.read_bytes() == marker


def test_a_new_unrecorded_domain_cannot_join_the_frozen_root(sealed_databases):
    site = sealed_databases
    with closing(sqlite3.connect(site.source / "models.sqlite3")) as db:
        db.execute("PRAGMA user_version=9")
    with pytest.raises(ValueError, match="SQLite"):
        importer.abort_before_activation(site.target, site.source, site.vault)
    assert site.marker.is_file() and site.target.state == "VERIFIED"


def test_abort_does_not_release_an_identical_replacement_during_commit(sealed_databases):
    site = sealed_databases
    path = site.paths["resources"]

    def replace():
        saved = path.rename(path.with_suffix(".saved"))
        path.write_bytes(saved.read_bytes())

    site.target.before_commit = replace
    with pytest.raises(ValueError):
        importer.abort_before_activation(site.target, site.source, site.vault)
    assert site.target.state == "ABORTED" and site.marker.is_file()
    site.target.before_commit = None
    importer.abort_before_activation(site.target, site.source, site.vault)
    assert not site.marker.exists()


@pytest.fixture
def sealed_records(tmp_path, offline_targets):
    from local_platform.generation_control.records import GenerationRecords

    source, vault = tmp_path / "records", tmp_path / "vault"
    source.mkdir()
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    generation = source / "generation"
    records = GenerationRecords(generation)
    for name, value in (
        ("plans/p", {"id": "p"}),
        ("jobs/j", {"plan_id": "p", "status": "failed"}),
        ("native-validation-records/j", {"job_id": "j"}),
        ("native-validations/index", {"job_id": "j"}),
        ("native-validations/older", {"job_id": "originally-absent"}),
        ("dataset-pins", {"pins": []}),
    ):
        records.write(generation / (name + ".json"), value)
    session = source / "capture/cap-one/session.json"
    session.parent.mkdir(parents=True)
    session.write_text('{"status":"saved"}')
    for key in ("models/large.bin", "generation/outputs/batch/episode.npz", "capture/cap-one/video.mp4"):
        file = source / key
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"unchanged")
    manifest = capture(source, vault)
    return SimpleNamespace(source=source, vault=vault, marker=source / freeze.MARKER, target=Target(manifest))


@pytest.mark.parametrize("at_commit", [False, True])
@pytest.mark.parametrize("state,member,change", [
    ("EMPTY", "generation/plans/p.json", "missing"),
    ("ABORTED", "generation/native-validation-records/j.json", "missing"),
    ("IMPORTING", "generation/native-validations/index.json", "edit"),
    ("VERIFIED", "generation/jobs/j.json", "queued"),
    ("VERIFIED", "generation/jobs/new.json", "new"),
    ("VERIFIED", "generation/native-validation-records/new.json", "new"),
    ("VERIFIED", "generation/dataset-pins.json", "link"),
    ("VERIFIED", "capture/cap-one/session.json", "missing"),
    ("VERIFIED", "external-session-owners/new.json", "open"),
])
def test_abort_rechecks_frozen_records(sealed_records, state, member, change, at_commit):
    site = sealed_records
    marker, path = site.marker.read_bytes(), site.source / member
    target = site.target
    target.state = state
    if state == "EMPTY":
        target.source = target.digest = None

    def alter():
        if change == "missing":
            path.rename(site.source.parent / "held")
        elif change == "link":
            path.symlink_to(path.rename(site.source.parent / "held"))
        elif change == "new":
            path.write_text('{"status":"failed"}')
        elif change == "open":
            path.parent.mkdir()
            path.write_text('{"state":"RUNNING"}')
        else:
            info = path.stat()
            value = path.read_bytes()
            updated = value.replace(b"failed", b"queued") if change == "queued" else value.replace(b'"j"', b'"x"')
            assert updated != value and len(value) == len(updated)
            path.write_bytes(updated)
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))

    if at_commit:
        target.before_commit = alter
    else:
        alter()
    with pytest.raises(ValueError):
        importer.abort_before_activation(target, site.source, site.vault, unimported=state == "EMPTY")
    assert target.state == ("ABORTED" if at_commit and state != "EMPTY" else state)
    assert site.marker.read_bytes() == marker
    with pytest.raises(RuntimeError, match="frozen"):
        freeze.claim_application_root(site.source)


def test_abort_rechecks_only_frozen_records_and_keeps_preexisting_gaps(sealed_records, monkeypatch):
    from local_platform.migration import files

    site = sealed_records
    accessed = set()
    regular = files.regular_stream

    def observe(path):
        accessed.add(path.relative_to(site.source).as_posix())
        return regular(path)

    monkeypatch.setattr(files, "regular_stream", observe)
    pointer = site.source / "generation/native-validations/index.json"

    def replace():
        original = pointer.rename(site.source.parent / "held")
        pointer.write_bytes(original.read_bytes())

    site.target.before_commit = replace
    with pytest.raises(ValueError, match="replaced"):
        importer.abort_before_activation(site.target, site.source, site.vault)
    assert site.marker.is_file() and site.target.state == "ABORTED"
    site.target.before_commit = None
    importer.abort_before_activation(site.target, site.source, site.vault)
    assert not site.marker.exists()
    assert accessed == {
        "generation/plans/p.json", "generation/jobs/j.json", "generation/native-validation-records/j.json",
        "generation/native-validations/index.json", "generation/native-validations/older.json",
        "generation/dataset-pins.json", "capture/cap-one/session.json",
    }
    assert not (site.source / "generation/native-validation-records/originally-absent.json").exists()


def assert_stale_source_rejected(site, files):
    initial = site.marker.read_bytes()
    with pytest.raises(ValueError, match="Frozen|frozen"):
        capture(site.source, site.vault)
    with pytest.raises(ValueError, match="Frozen|frozen"):
        importer.activate(site.target, source_id=site.target.source, source=site.source, vault=site.vault,
                          current_files=files)
    assert site.target.state == "VERIFIED" and site.marker.read_bytes() == initial
    assert not (files / "migration-handoff.json").exists() and not (files / "database-authority.json").exists()


def test_reuse_and_activation_read_frozen_wal_before_selecting_target(sealed_databases, tmp_path):
    site = sealed_databases
    files = tmp_path / "active"
    materialize(site.vault, files)
    path = site.paths["cluster"]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        with db:
            db.execute("UPDATE attempts SET value='new', pid=42")
        assert path.with_name(path.name + "-wal").stat().st_size > 0
        assert_stale_source_rejected(site, files)
        with db:
            db.execute("UPDATE attempts SET value='old'")
        assert capture(site.source, site.vault)["sha256"] == site.target.digest
        importer.activate(site.target, source_id=site.target.source, source=site.source, vault=site.vault,
                          current_files=files)
    assert site.target.state == "ACTIVE"


def test_reuse_and_activation_check_generation_state_without_rereading_large_files(sealed_records, tmp_path, monkeypatch):
    from local_platform.migration import snapshot

    site = sealed_records
    files = tmp_path / "active"
    materialize(site.vault, files)
    job = site.source / "generation/native-validation-records/j.json"
    before = job.read_bytes()
    job.write_bytes(before.replace(b'"j"', b'"k"'))
    assert job.read_bytes() != before
    assert_stale_source_rejected(site, files)
    job.write_bytes(before)
    monkeypatch.setattr(snapshot, "stream_digest", Mock(side_effect=AssertionError("unexpected vault byte scan")))
    importer.activate(site.target, source_id=site.target.source, source=site.source, vault=site.vault,
                      current_files=files)
    assert site.target.state == "ACTIVE"


@pytest.mark.parametrize("fault", ["missing", "wrong", "corrupt", "incomplete", "swapped", "changed-root"])
def test_activation_needs_matching_vault_catalogue_and_unchanged_roots(pair, fault, monkeypatch):
    initial = pair.marker.read_bytes()
    if fault == "missing":
        pair.selection.pop("vault")
    elif fault == "wrong":
        pair.a.digest = "0" * 64
    elif fault == "corrupt":
        (pair.vault / "snapshot.json").write_text("{}")
    elif fault == "incomplete":
        key, _, _ = pair.a.artifacts.pop()
        (pair.live / key).unlink()
    else:
        original = handoff.verify_frozen_state

        def swap(*args):
            original(*args)
            if fault == "swapped":
                (pair.live / "runs/a").write_bytes(b"edited")
            else:
                (pair.source / freeze.OWNER).rename(pair.source / "prior")
                (pair.source / freeze.OWNER).touch()

        monkeypatch.setattr(handoff, "verify_frozen_state", swap)
    with pytest.raises(ValueError, match="vault|manifest|changed"):
        importer.activate(pair.a, current_files=pair.live, **pair.selection)
    assert pair.marker.read_bytes() == initial and pair.a.state == "VERIFIED"
    assert not (pair.live / "migration-handoff.json").exists() and not (pair.live / "database-authority.json").exists()


def test_abort_reads_wal_history_without_rechecking_artifacts_or_process_ids(sealed_databases, monkeypatch):
    from local_platform.migration import snapshot

    site = sealed_databases
    monkeypatch.setattr(snapshot, "stream_digest", Mock(side_effect=AssertionError("unexpected byte scan")))
    path = site.paths["cluster"]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        with db:
            db.execute("UPDATE attempts SET value='new', pid=42")
        assert path.with_name(path.name + "-wal").stat().st_size > 0
        with pytest.raises(ValueError):
            importer.abort_before_activation(site.target, site.source, site.vault)
        assert site.target.state == "VERIFIED" and site.marker.is_file()
        with db:
            db.execute("UPDATE attempts SET value='old'")
        importer.abort_before_activation(site.target, site.source, site.vault)
    assert not site.marker.exists()


def test_abort_does_not_expect_retired_history_to_be_live_databases(sealed_databases, tmp_path):
    from local_platform.migration.history import preserve

    site = sealed_databases
    recovered, vault = tmp_path / "recovered", tmp_path / "vault2"
    recovered.mkdir()
    with closing(sqlite3.connect(recovered / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    assert preserve(site.vault, recovered, site.manifest)
    current = capture(recovered, vault, history_from=(site.vault, site.manifest["sha256"]))
    assert current["retained_history"] and not current["history"]
    importer.abort_before_activation(Target(current), recovered, vault)
    assert not (recovered / freeze.MARKER).exists()
    assert not (recovered / "cluster-attempts.sqlite3").exists()


def test_already_released_abort_does_not_unlink_a_later_marker(pair):
    importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.a.state == "ABORTED" and not pair.marker.exists()
    with closing(sqlite3.connect(pair.source / "platform.sqlite3")) as db:
        db.execute("CREATE TABLE later(id INTEGER PRIMARY KEY)")
    pair.a.before_commit = lambda: pair.marker.write_bytes(b"later")
    importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.marker.read_bytes() == b"later"


def test_aborted_database_commit_does_not_unfreeze_before_success(pair):
    pair.a.before_commit = Mock(side_effect=OSError("disconnect"))
    with pytest.raises(OSError, match="disconnect"):
        importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.marker.is_file() and pair.a.state == "VERIFIED"


def test_interrupted_abort_after_commit_rechecks_the_target_before_releasing(pair, monkeypatch):
    unlink = os.unlink

    def interrupt(path, **kwargs):
        if path == freeze.MARKER:
            assert os.path.samestat(os.fstat(kwargs["dir_fd"]), pair.source.stat())
            raise OSError("marker still retained")
        return unlink(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", interrupt)
        with pytest.raises(OSError, match="retained"):
            importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.a.state == "ABORTED" and pair.marker.exists()
    importer.activate(pair.b, current_files=pair.spare, **pair.selection)
    with pytest.raises(ValueError, match="another target"):
        importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.marker.is_file() and pair.b.state == "ACTIVE"


def test_unimported_snapshot_requires_an_explicit_empty_target_and_blocks_stale_activation(pair):
    pair.a.state, pair.a.source, pair.a.digest = "EMPTY", None, None
    with pytest.raises(RuntimeError, match="no matching"):
        importer.abort_before_activation(pair.a, pair.source, pair.vault)
    with freeze.legacy_ownership(pair.source), pytest.raises(BlockingIOError):
        importer.abort_before_activation(pair.a, pair.source, pair.vault, unimported=True)
    before = pair.marker.read_bytes()
    pair.a.before_commit = Mock(side_effect=OSError("lost connection"))
    with pytest.raises(OSError, match="lost connection"):
        importer.abort_before_activation(pair.a, pair.source, pair.vault, unimported=True)
    assert pair.marker.read_bytes() == before
    pair.a.before_commit = None
    released = importer.abort_before_activation(pair.a, pair.source, pair.vault, unimported=True)
    assert released == {"target_state": "EMPTY", "source_id": pair.b.source}
    assert not pair.marker.exists() and pair.a.state == "EMPTY"
    with freeze.claim_application_root(pair.source):
        assert (pair.vault / "snapshot.json").is_file()
    with pytest.raises(ValueError, match="ordinary migration"):
        importer.activate(pair.b, current_files=pair.spare, **pair.selection)


@pytest.mark.parametrize("fault", [
    "selected", "other", "legacy", "extra", "missing", "source", "digest", "files", "bound", "ticket", "linked",
    "IMPORTING", "VERIFIED", "ACTIVE", "FROZEN", "ABORTED",
])
def test_unimported_snapshot_refuses_any_prior_handoff_or_uncertain_authority(pair, fault):
    pair.a.state, pair.a.source, pair.a.digest = "EMPTY", None, None
    if fault == "selected":
        importer.activate(pair.b, current_files=pair.spare, **pair.selection)
    elif fault in {"other", "legacy", "extra"}:
        change = {"other": {"source_id": str(uuid4())}, "legacy": {"schema": "obsolete"}, "extra": {"other": 0}}
        pair.marker.write_text(json.dumps(dict(json.loads(pair.marker.read_text()), **change[fault])))
    elif fault == "missing":
        pair.marker.unlink()
    elif fault == "linked":
        database = pair.source / "platform.sqlite3"
        database.symlink_to(database.rename(pair.source.parent / "other.sqlite3"))
    elif fault in {"source", "digest"}:
        setattr(pair.a, fault, getattr(pair.b, fault))
    elif fault in {"files", "bound", "ticket"}:
        path = {"files": "migration-file-source.json", "bound": "database-authority.json",
                "ticket": "migration-handoff.json"}[fault]
        (pair.source / path).write_text("{}")
    else:
        pair.a.state = fault
    marker = pair.marker.read_bytes() if pair.marker.exists() else None
    with pytest.raises((RuntimeError, ValueError)):
        importer.abort_before_activation(pair.a, pair.source, pair.vault, unimported=True)
    assert (pair.marker.read_bytes() if pair.marker.exists() else None) == marker


def test_empty_pilot_still_starts_without_a_migrated_root(pair, tmp_path, monkeypatch):
    pair.a.state, pair.a.source, pair.a.digest = "EMPTY", None, None
    with pytest.raises(RuntimeError, match="initialized empty"):
        importer.activate(pair.a, empty=True, current_files=pair.live)
    importer.activate(pair.a, empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(tmp_path / "mock-credential"))
    root = tmp_path / "pilot"
    (root / "runs/empty").mkdir(parents=True)
    with freeze.claim_application_root(root):
        require_instance(root, pair.a.instance)
    # Existing non-migrated installations need no new handoff to restart.
    prior = root / "database-authority.json"
    identity = prior.read_bytes()
    (root / "runs/log.txt").write_bytes(b"prior run")
    with freeze.claim_application_root(root):
        assert prior.read_bytes() == identity
        assert (root / "runs/log.txt").read_bytes() == b"prior run"
    with pytest.raises(RuntimeError, match="empty PostgreSQL"), freeze.claim_application_root(pair.spare):
        pytest.fail("empty database adopted a migrated file root")


@pytest.mark.parametrize("operation", ["empty", "import"])
@pytest.mark.parametrize("prior", [
    "tasks", "remote_attempts", "artifact_uploads", "business_work", "business_events", "source", "digest",
])
def test_empty_state_with_prior_work_is_not_a_fresh_business_database(pair, operation, prior):
    target = pair.a
    target.state, target.source, target.digest = "EMPTY", None, None
    with closing(sqlite3.connect(":memory:")) as ledger:
        target.ledger = ledger
        ledger.executescript("""
            CREATE TABLE tasks(id); CREATE TABLE remote_attempts(id); CREATE TABLE artifact_uploads(id);
            CREATE TABLE business_work(id); CREATE TABLE business_events(id);
        """)
        if prior in {"source", "digest"}:
            setattr(target, prior, getattr(pair.b, prior))
        else:
            ledger.execute(f"INSERT INTO {prior} VALUES(1)")
        with pytest.raises(RuntimeError, match="unbound|existing remote work"):
            if operation == "empty":
                importer.activate(target, empty=True)
            else:
                importer.import_snapshot(target, pair.vault)
        assert target.state == "EMPTY"
        if prior not in {"source", "digest"}:
            assert ledger.execute(f"SELECT id FROM {prior}").fetchall() == [(1,)]


@pytest.mark.parametrize("legacy", [
    "models.sqlite3", "resources/resources.sqlite3", "migration-handoff.json", "migration-history-source.json",
    "migration-history/cluster.jsonl",
])
def test_empty_pilot_cannot_claim_an_incomplete_legacy_root(pair, tmp_path, monkeypatch, legacy):
    target = pair.a
    target.state, target.source, target.digest = "ACTIVE", None, None
    root = tmp_path / "pilot"
    evidence = root / legacy
    evidence.parent.mkdir(parents=True)
    evidence.write_bytes(b"prior")
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(tmp_path / "mock-credential"))
    with pytest.raises(RuntimeError, match="empty PostgreSQL"), freeze.claim_application_root(root):
        pytest.fail("a partial old root became bound to the pilot")
    assert not (root / "database-authority.json").exists()
    assert evidence.read_bytes() == b"prior"


@pytest.mark.parametrize("extra", [[], ["--unimported"]])
def test_cli_distinguishes_unimported_snapshot_from_an_import(monkeypatch, extra):
    monkeypatch.setattr(importer, "abort_before_activation", abort := Mock(return_value={}))
    cli.main(["abort-before-activation", "--credential-file", "test", "--source", "db", "--vault", "v", *extra])
    abort.assert_called_once_with(Path("test"), Path("db"), Path("v"), unimported=bool(extra))


def test_cli_requires_explicit_cutover_paths_and_empty_has_no_source(monkeypatch):
    monkeypatch.setattr(importer, "activate", activate := Mock())
    base = ["activate", "--credential-file", "credential"]
    for args in (["--empty", "--source", "old"], ["--empty", "--vault", "v"], ["--source-id", "abc"],
                 ["--source-id", "abc", "--source", "old", "--current-files", "live"],
                 ["--source-id", "abc", "--current-files", "live"]):
        with pytest.raises(SystemExit):
            cli.main([*base, *args])
    activate.assert_not_called()
    cli.main([*base, "--source-id", "abc", "--source", "old", "--current-files", "live", "--vault", "v"])
    activate.assert_called_once_with(Path("credential"), source_id="abc", empty=False, scope="business",
                                     source=Path("old"), current_files=Path("live"), vault=Path("v"))
    cli.main([*base, "--empty"])
    activate.assert_called_with(Path("credential"), source_id=None, empty=True, scope="business",
                                source=None, current_files=None, vault=None)
