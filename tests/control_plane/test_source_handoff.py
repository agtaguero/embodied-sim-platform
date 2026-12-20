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
def pair(tmp_path, monkeypatch):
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
    for module in (postgres, importer):
        monkeypatch.setattr(module, "connect", lambda target: nullcontext(target))
        monkeypatch.setattr(module, "require_schema", lambda *args, **kwargs: None)
    monkeypatch.setattr(postgres, "credential_path", lambda: a)
    monkeypatch.delenv("SIM_PLATFORM_DOMAIN_BACKEND", raising=False)
    return SimpleNamespace(a=a, b=b, source=source, vault=vault, live=live, spare=spare,
                           marker=source / freeze.MARKER, selection={"source": source, "source_id": a.source})


@pytest.mark.parametrize("operation", [
    "hydrate", "activate-origin", "activate-files", "abort-source", "abort-vault",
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


@pytest.mark.parametrize("step", ["migration-handoff.json", freeze.MARKER, "database-authority.json", "commit"])
@pytest.mark.parametrize("abort", [False, True])
def test_pending_cutover_can_resume_or_abort_after_each_durable_write(pair, monkeypatch, step, abort):
    write = handoff.publish

    def interrupt(path, value):
        write(path, value)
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


@pytest.mark.parametrize("failure", ["source", "freeze", "target"])
def test_abort_rechecks_the_marker_and_root_after_database_commit(pair, failure):
    def concurrent_change():
        if failure == "source":
            database = pair.source / "platform.sqlite3"
            database.rename(pair.source / "saved")
        else:
            changed = json.loads(pair.marker.read_bytes())
            if failure == "freeze":
                changed["source_id"] = str(uuid4())
            else:
                changed["target"] = {"snapshot_sha256": pair.a.digest, "instance_id": pair.a.instance,
                                     "file_id": str(uuid4())}
            pair.marker.write_text(json.dumps(changed))

    pair.a.before_commit = concurrent_change
    with pytest.raises(ValueError, match="run database|identities differ|selection changed"):
        importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.a.state == "ABORTED" and pair.marker.is_file()


def test_already_released_abort_does_not_unlink_a_later_marker(pair):
    importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.a.state == "ABORTED" and not pair.marker.exists()
    pair.a.before_commit = lambda: pair.marker.write_bytes(b"later")
    importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.marker.read_bytes() == b"later"


def test_aborted_database_commit_does_not_unfreeze_before_success(pair):
    pair.a.before_commit = Mock(side_effect=OSError("disconnect"))
    with pytest.raises(OSError, match="disconnect"):
        importer.abort_before_activation(pair.a, pair.source, pair.vault)
    assert pair.marker.is_file() and pair.a.state == "VERIFIED"


def test_interrupted_abort_after_commit_rechecks_the_target_before_releasing(pair, monkeypatch):
    unlink = Path.unlink

    def interrupt(path, **kwargs):
        if path == pair.marker:
            raise OSError("marker still retained")
        return unlink(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupt)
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
    for args in (["--empty", "--source", "old"], ["--source-id", "abc"],
                 ["--source-id", "abc", "--current-files", "live"]):
        with pytest.raises(SystemExit):
            cli.main([*base, *args])
    activate.assert_not_called()
    cli.main([*base, "--source-id", "abc", "--source", "old", "--current-files", "live"])
    activate.assert_called_once_with(Path("credential"), source_id="abc", empty=False, scope="business",
                                     source=Path("old"), current_files=Path("live"))
    cli.main([*base, "--empty"])
    activate.assert_called_with(Path("credential"), source_id=None, empty=True, scope="business",
                                source=None, current_files=None)
