"""Exercise the receipt SELECT without a running controller or PostgreSQL."""

from contextlib import nullcontext
import sqlite3
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.generation_control.import_requests import DatasetImports


@pytest.fixture
def ledger():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE dataset_import_requests(request_id,task_id,dataset_id,registration_warning,error,
            retry_at,publication_deadline);
        CREATE TABLE tasks(id,project_id,scope,source_id,status,desired_state,current_attempt_id,stop_reason,revision);
        CREATE TABLE publications(task_id);
        CREATE TABLE task_attempts(task_id,attempt_id,reclaimed);
        CREATE TABLE remote_attempts(task_id,attempt_id,cleanup_complete);
        INSERT INTO dataset_import_requests VALUES('upload','t',NULL,NULL,NULL,NULL,NULL);
        INSERT INTO tasks VALUES('t','default','dataset_import','upload','QUEUED','RUN',NULL,NULL,4);
    """)

    def read_only(*, read_only):
        assert read_only
        return nullcontext()

    store = SimpleNamespace(unit_of_work=read_only, db=SimpleNamespace(
        execute=lambda sql, params: db.execute(sql.replace("%s", "?"), params)))
    imports = DatasetImports.__new__(DatasetImports)
    imports.store = store
    try:
        yield db, imports
    finally:
        db.close()


@pytest.mark.parametrize("status", ["QUEUED", "STARTING", "RUNNING", "CANCELLING", "RECOVERY_REQUIRED",
                                    "FINALIZING", "SUCCEEDED"])
def test_import_only_offers_cancel_for_active_tasks(ledger, status):
    db, imports = ledger
    db.execute("UPDATE tasks SET status=?", (status,))
    receipt = imports.get("upload")
    assert receipt["task_id"] == "t" and receipt["task_revision"] == 4 and receipt["task_status"] == status
    assert receipt["task_action"] == ("cancel" if status in {"QUEUED", "STARTING", "RUNNING"} else None)
    assert receipt["status"] == ("FINALIZING" if status == "SUCCEEDED" else status)
    db.execute("UPDATE tasks SET desired_state='CANCEL'")
    assert imports.get("upload")["task_action"] is None


@pytest.mark.parametrize("status", ["CANCELLED", "EXPIRED", "FAILED"])
def test_retry_uses_same_task_and_waits_for_every_attempt_to_be_reclaimed(ledger, status):
    db, imports = ledger
    db.execute("UPDATE tasks SET status=?, revision=5, stop_reason='stopped'", (status,))
    initial = imports.get("upload")
    assert initial["status"] == "FAILED" and initial["task_status"] == status
    assert initial["error"] == "stopped" and initial["task_action"] == "retry" and not initial["cleanup_pending"]
    db.executescript("""
        UPDATE tasks SET current_attempt_id='current';
        INSERT INTO task_attempts VALUES('t','previous',0),('t','current',1),('other','attempt',0);
        INSERT INTO remote_attempts VALUES('t','current',1);
    """)
    assert imports.get("upload")["cleanup_pending"]
    db.execute("UPDATE task_attempts SET reclaimed=1 WHERE attempt_id='previous'")
    db.execute("UPDATE remote_attempts SET cleanup_complete=0")
    assert imports.get("upload")["task_action"] is None
    db.execute("DELETE FROM remote_attempts")
    assert imports.get("upload")["cleanup_pending"]
    db.execute("INSERT INTO remote_attempts VALUES('other','current',1)")
    assert imports.get("upload")["task_action"] is None
    db.execute("UPDATE remote_attempts SET task_id='t'")
    ready = imports.get("upload")
    assert ready["task_revision"] == 5 and ready["task_action"] == "retry" and not ready["cleanup_pending"]
    db.execute("INSERT INTO publications VALUES('t')")
    published = imports.get("upload")
    assert published["task_action"] is None and not published["cleanup_pending"]


def test_import_publication_errors_and_existing_datasets_do_not_requeue(ledger):
    db, imports = ledger
    db.execute("UPDATE tasks SET status='FAILED'")
    db.execute("UPDATE dataset_import_requests SET error='publication error'")
    failed = imports.get("upload")
    assert failed["error"] == "publication error" and failed["task_action"] is None
    db.execute("UPDATE dataset_import_requests SET dataset_id='kept',error=NULL,registration_warning='warning'")
    ready = imports.get("upload")
    assert ready["status"] == "READY" and ready["dataset_id"] == "kept" and ready["task_action"] is None
    assert ready["data_asset_registration_error"] == "warning"


@pytest.mark.parametrize("column", ["project_id", "scope", "source_id"])
def test_import_cannot_disclose_a_different_task(ledger, column):
    db, imports = ledger
    db.execute(f"UPDATE tasks SET {column}='other'")
    with pytest.raises(HTTPException) as failure:
        imports.get("upload")
    assert failure.value.status_code == 404
