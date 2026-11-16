"""ASGI ownership gates recovery and survives incomplete service shutdown."""
import json
import sqlite3

import pytest

from local_platform.execution_capacity import CapacityOwnershipError, ExecutionCapacity
from local_platform.app.factory import create_app
from tests.control_plane.authenticated import authenticated_client


def _connections(app):
    return (app.state.manager.store.db, app.state.manager.models.db,
            app.state.resources.repository.db, app.state.data_assets.repository.db)


def _close_connections(app):
    # Manager's existing metadata connections outlive normal ASGI shutdown.
    # Tests own these isolated apps and retire the remaining handles explicitly.
    for connection in _connections(app):
        connection.close()


def _threads(app):
    manager = app.state.manager
    values = [manager.thread, manager.models.pretrained.thread]
    for name in ("generation", "capture", "rollout_assets", "dataset_compositions", "official_acquisitions"):
        service = getattr(app.state, name)
        values.extend(getattr(service, "threads", []))
        values.append(getattr(service, "thread", None))
    return [thread for thread in values if thread is not None]


def _assert_closed(connection):
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


def test_second_app_cannot_recover_live_capture_pins_or_lineage_before_ownership(tmp_path):
    directory = tmp_path / "data"
    first = create_app(directory)
    second = None
    lease = None
    try:
        with authenticated_client(first) as client:
            manager = first.state.manager
            lease = manager.compute_lock.claim("capture", "publication-in-progress")
            owner_id = manager.compute_lock.snapshot()["owner_id"]

            # These are real persisted recovery boundaries, populated after the
            # owning service starts. No native/GPU work is needed to expose an
            # unauthorized constructor's destructive recovery.
            session_dir = first.state.capture.root / "cap-live"
            output = session_dir / "output" / "complete-candidate.bin"
            output.parent.mkdir(parents=True)
            output.write_bytes(b"complete candidate owned by the first controller")
            session = session_dir / "session.json"
            session.write_text(json.dumps({"id": "cap-live", "status": "recording"}))
            session_bytes, output_bytes = session.read_bytes(), output.read_bytes()

            resource = first.state.resources.create({"kind": "asset", "name": "Pending evaluation input",
                "data": {"asset_type": "object", "format": "primitive"}})
            repository = first.state.resources.repository
            with repository.transaction():
                # Resource plans conservatively pin before their separate Store
                # write commits. A competing constructor must not remove it.
                repository.pin("resource_evaluation_plan", "pending-plan-write", resource["version_id"])
            expected_pin = ("resource_evaluation_plan", "pending-plan-write", resource["version_id"])

            ledger = first.state.generation.root / "source-families.json"
            ledger.write_text(json.dumps({"already-owned-family": "DEV"}))
            ledger_bytes = ledger.read_bytes()
            with first.state.data_assets.repository.transaction() as db:
                db.execute("INSERT INTO family_splits VALUES(?,?)", ("pending-ledger-family", "TRAIN"))

            def assert_live_state_unchanged():
                assert session.read_bytes() == session_bytes
                assert output.read_bytes() == output_bytes
                assert ledger.read_bytes() == ledger_bytes
                with repository.lock:
                    pins = [tuple(row) for row in repository.db.execute(
                        "SELECT owner_kind,owner_id,target_id FROM resource_external_references")]
                assert expected_pin in pins
                lease.assert_current()
                assert manager.compute_lock.snapshot()["owner_id"] == owner_id

            second = create_app(directory)
            assert second.state.manager.compute_lock.snapshot()["status"] == "unavailable"
            assert second.state.capture._recovered is False
            assert_live_state_unchanged()
            with pytest.raises(CapacityOwnershipError, match="still owns"):
                with authenticated_client(second):
                    pytest.fail("A second controller must fail before ASGI startup completes")
            assert_live_state_unchanged()
            response = client.get("/api/execution-capacity")
            assert response.status_code == 200 and response.json()["owner_id"] == owner_id
            assert all(connection.execute("SELECT 1").fetchone()[0] == 1 for connection in _connections(first))
            lease.release()
            lease = None
    finally:
        if lease is not None:
            # Only relevant when an assertion fails before normal shutdown.
            try:
                lease.release("failed")
            except CapacityOwnershipError:
                pass
        _close_connections(first)
        if second is not None:
            _close_connections(second)


@pytest.mark.parametrize("failed_service", ["capture", "official_acquisitions", "dataset_compositions",
                                           "generation", "rollout_assets"])
def test_any_service_close_failure_retains_draining_owner_and_databases(tmp_path, monkeypatch, failed_service):
    directory = tmp_path / "data"
    app = create_app(directory)
    service = getattr(app.state, failed_service)
    original_close = service.close
    injected = RuntimeError("Injected unfinished service publication")

    def unfinished_close():
        raise injected

    monkeypatch.setattr(service, "close", unfinished_close)
    lease = None
    try:
        with pytest.raises(RuntimeError, match="服务收尾未完成") as failure:
            with authenticated_client(app):
                lease = app.state.manager.compute_lock.claim("generation", "finishing-publication")
                owner_id = lease.owner
        assert failure.value.__cause__ is injected
        manager = app.state.manager
        snapshot = manager.compute_lock.snapshot()
        assert manager._started and snapshot["status"] == "draining"
        assert snapshot["owner_id"] == owner_id and snapshot["accepting"] is False
        if failed_service == "rollout_assets":
            assert service.ownership is not None and not service.ownership.closed
        else:
            assert any(thread.is_alive() for thread in _threads(app))
        assert manager.compute_lock.claim("generation", "late", timeout=0) is None
        lease.assert_current()
        # The still-live service may finish writing through each shared database.
        for connection in _connections(app):
            assert connection.execute("SELECT 1").fetchone()[0] == 1
        replacement = ExecutionCapacity(directory)
        try:
            with pytest.raises(CapacityOwnershipError, match="still owns"):
                replacement.start()
        finally:
            replacement.close()
    finally:
        monkeypatch.setattr(service, "close", original_close)
        original_close()
        if lease is not None:
            try:
                lease.release()
            except CapacityOwnershipError:
                pass
        app.state.manager.close()
        _close_connections(app)
    assert not any(thread.is_alive() for thread in _threads(app))


@pytest.mark.parametrize("stage", ["models", "resource_evaluation", "generation", "capture"])
def test_partial_start_failure_reaps_started_services_and_releases_owner(tmp_path, monkeypatch, stage):
    directory = tmp_path / "data"
    app = create_app(directory)
    service = app.state.manager.models if stage == "models" else getattr(app.state, stage)
    original_start = service.start
    injected = RuntimeError("startup-failed-" + stage)

    def partial_start():
        original_start()
        raise injected

    monkeypatch.setattr(service, "start", partial_start)
    try:
        with pytest.raises(RuntimeError, match="startup-failed-" + stage) as failure:
            with authenticated_client(app):
                pytest.fail("Partial startup failure must prevent serving requests")
        assert failure.value is injected
        assert app.state.manager._started is False
        assert app.state.manager.compute_lock.snapshot()["status"] == "unavailable"
        assert not any(thread.is_alive() for thread in _threads(app))
        _assert_closed(app.state.resources.repository.db)
        _assert_closed(app.state.data_assets.repository.db)
        replacement = ExecutionCapacity(directory).start()
        try:
            assert replacement.snapshot()["status"] == "ready"
            assert replacement.snapshot()["active"] == []
        finally:
            replacement.close()
    finally:
        _close_connections(app)
