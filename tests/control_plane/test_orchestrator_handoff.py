"""Boot, failover and file ownership without connecting to a database or cluster."""

from contextlib import ExitStack, closing, contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
import sqlite3
import threading

import pytest

from local_platform.app import orchestrator
from local_platform.migration.handoff import prepare_activation
from local_platform.migration.materialize import materialize
from local_platform.migration.snapshot import capture
from local_platform.persistence import postgres
from local_platform.persistence.controller_lease import ControllerTerm
from local_platform.persistence.freeze import legacy_ownership


@pytest.fixture
def migrated(tmp_path, monkeypatch):
    source, vault, files = [tmp_path / part for part in ("original", "vault", "pvc/platform")]
    old = "runs/one/trace.txt"
    (source / old).parent.mkdir(parents=True)
    (source / old).write_text("prior run")
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    manifest = capture(source, vault)
    files.parent.mkdir()
    materialize(vault, files)

    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    credential = tmp_path / "credential"
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(credential))
    authority = ["ACTIVE", str(uuid4()), manifest["source_id"], manifest["sha256"]]
    with ExitStack() as roots:
        artifacts = [(r["path"], r["sha256"], r["bytes"]) for r in manifest["files"] if r["kind"] == "artifact"]
        prepare_activation(roots, source, files, manifest["source_id"], manifest["sha256"], authority[1], artifacts,
                           vault=vault)
    db = Mock(broken=False)
    db.execute.return_value.fetchone.side_effect = lambda: tuple(authority)
    monkeypatch.setattr(postgres, "connect", lambda _: nullcontext(db))
    monkeypatch.setattr(postgres, "require_schema", lambda _: None)
    lease = Mock(holder="controller", seconds=60, authority_open=True, db=Mock(broken=False))
    lease.campaign.return_value = None
    monkeypatch.setattr(orchestrator, "ControllerLease", lambda *_: lease)
    worker = Mock(configuration=SimpleNamespace(routes={}, namespace="tests", artifact_backend="s3"))
    worker.store.directory = files
    worker.store.database.credential = credential
    worker.store.db.broken = False
    return SimpleNamespace(lease=lease, executor=worker, root=files, authority=authority, old=old)


@pytest.mark.parametrize("mismatch", ["no-volume", "source", "snapshot", "instance", "inactive", "spare"])
def test_incorrect_import_cannot_campaign_or_recover(migrated, tmp_path, mismatch):
    rig = migrated
    if mismatch == "no-volume":
        rig.executor.store.directory = tmp_path / "ephemeral"
    elif mismatch == "spare":
        spare = tmp_path / "spare"
        materialize(tmp_path / "vault", spare)
        rig.executor.store.directory = spare
    elif mismatch == "instance":
        with closing(orchestrator.Orchestrator(rig.executor)):
            pass
        rig.lease.campaign.reset_mock()
        rig.authority[1] = str(uuid4())
    elif mismatch == "inactive":
        rig.authority[0] = "FROZEN"
    else:
        rig.authority[2 if mismatch == "source" else 3] = str(uuid4()) if mismatch == "source" else "0" * 64
    with pytest.raises(RuntimeError, match="Hydrate|authority"):
        with closing(orchestrator.Orchestrator(rig.executor)):
            pass
    if mismatch == "spare":
        assert not (spare / "database-authority.json").exists()
    rig.lease.campaign.assert_not_called()
    rig.executor.store.pending_stops.assert_not_called()
    rig.lease.close.assert_called()
    with legacy_ownership(rig.root):
        assert (rig.root / rig.old).read_text() == "prior run"


def test_restart_and_standby_hold_the_bound_root_until_closed(migrated, monkeypatch):
    rig = migrated
    for epoch in [1, 2]:
        rig.lease.campaign.return_value = None
        with closing(orchestrator.Orchestrator(rig.executor)) as candidate:
            assert candidate.health()["ready"] and candidate.health()["role"] == "standby"
            with pytest.raises(BlockingIOError), legacy_ownership(rig.root):
                pytest.fail("The active file root was not protected")
            term = ControllerTerm(rig.lease.holder, epoch)
            rig.lease.campaign.return_value = term
            assert candidate.campaign()
            assert candidate.health()["role"] == "primary"
            assert candidate.health()["live"] and not candidate.health()["ready"]
            reconcile = Mock(side_effect=[True, RuntimeError("interrupted pass"), True])
            monkeypatch.setattr(candidate, "_reconcile", reconcile)
            assert candidate.recover()
            assert not candidate.health()["ready"]
            with pytest.raises(RuntimeError, match="interrupted"):
                candidate.reconcile_once()
            assert not candidate.health()["ready"]
            assert candidate.reconcile_once() and candidate.health()["ready"]
            term.revoked.set()
            assert not candidate.health()["ready"]
        with legacy_ownership(rig.root):
            assert (rig.root / rig.old).read_text() == "prior run"


@pytest.mark.parametrize("startup_failure", [False, True])
def test_domain_startup_keeps_the_lock_through_recovery_and_shutdown(migrated, monkeypatch, startup_failure):
    from local_platform.app import factory

    rig, stop, steps = migrated, threading.Event(), []
    rig.lease.campaign.return_value = ControllerTerm(rig.lease.holder, 1)

    def locked(step):
        with pytest.raises(BlockingIOError), legacy_ownership(rig.root):
            pytest.fail("Unexpected opportunity for an offline freeze")
        steps.append(step)

    def compose(*args, **kwargs):
        locked("compose")
        if startup_failure:
            raise RuntimeError("composition failed")
        return ()

    @contextmanager
    def consumers(*, on_closed):
        locked("start")
        yield
        locked("stop")
        on_closed()

    def reconcile(*, claim_new, attempt_ids=None):
        locked("dispatch" if claim_new else "recovery")
        if claim_new:
            stop.set()

    mock_watch = Mock()
    mock_watch.drain.return_value = (set(), True)
    monkeypatch.setattr(orchestrator, "ObjectWatch", lambda client: mock_watch)
    monkeypatch.setattr(factory, "_compose", compose)
    monkeypatch.setattr(factory, "domain_runtime", consumers)
    with closing(orchestrator.Orchestrator(rig.executor)) as controller:
        monkeypatch.setattr(controller, "_reconcile", reconcile)
        monkeypatch.setattr(controller.service, "start_diagnostic_retention", lambda: None)
        if startup_failure:
            with pytest.raises(RuntimeError, match="composition failed"):
                controller.run(stop)
            assert steps == ["recovery", "compose"]
        else:
            controller.run(stop)
            assert steps == ["recovery", "compose", "start", "dispatch", "stop"]
        mock_watch.close.assert_called_once()
    with legacy_ownership(rig.root):
        assert (rig.root / rig.old).read_text() == "prior run"


def test_primary_eligibility_tracks_dispatch_errors_separately_from_attempt_retries(migrated):
    rig = migrated
    rig.lease.campaign.return_value = ControllerTerm(rig.lease.holder, 1)
    store = rig.executor.store
    store.pending_stops.return_value = store.awaiting_publication.return_value = []
    store.list.return_value = []
    store.prepare_queued.side_effect = [RuntimeError("queue unavailable"), None, None, None]
    with closing(orchestrator.Orchestrator(rig.executor)) as primary:
        primary.next_inventory = float("inf")
        assert primary.reconcile_once()
        assert primary.health()["live"] and not primary.health()["ready"]
        store.list.return_value = [{"attempt_id": "a", "state": "running"}]
        rig.executor.reconcile.side_effect = RuntimeError("temporary error for this attempt")
        assert primary.reconcile_once()
        rig.executor.reconcile.assert_called_with("a")
        assert primary.health()["ready"]
        store.enforce_deadlines.side_effect = RuntimeError("cannot enforce deadlines")
        assert primary.reconcile_once()
        assert not primary.health()["ready"]
        store.enforce_deadlines.side_effect = None
        assert primary.reconcile_once() and primary.health()["ready"]
