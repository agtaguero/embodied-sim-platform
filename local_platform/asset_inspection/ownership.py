"""Fence a durable report independently of the Pod's private staging volume."""
from contextlib import contextmanager
import json


_LOCK = 1485029823
_PROTOCOL = 'postgres-report-lock.v1'


@contextmanager
def report_writer(repo, report, directory_id, lease):
    if directory_id:
        report['staging_directory_id'] = directory_id
    if not directory_id or getattr(repo.db, 'dialect', None) != 'postgresql' or not getattr(lease, 'remote', False):
        yield
        return
    # This is the same session that writes the report. It holds no transaction
    # while the native worker runs; if the connection dies it cannot publish.
    parameters = (_LOCK, report['id'])
    with repo.lock:
        repo.db.execute('SELECT pg_advisory_lock_shared(?,hashtext(?))', parameters)
    report['staging_writer'] = {'protocol': _PROTOCOL, 'scope': lease.scope, 'source_id': lease.run_id}
    try:
        yield
    finally:
        with repo.lock:
            if not repo.db.connection.closed:
                repo.db.execute('SELECT pg_advisory_unlock_shared(?,hashtext(?))', parameters)


def recover_detached(repo, identifier, directory_id, finished_at):
    """Release the database pin only after both the writer and its workers are gone."""
    with repo.transaction():
        row = repo.db.execute('SELECT document FROM asset_inspections WHERE id=?', (identifier,)).fetchone()
        if not row:
            return
        report = json.loads(row[0])
        writer = report.get('staging_writer') or {}
        if (report['status'] != 'running' or report.get('staging_directory_id') == directory_id
                or writer.get('protocol') != _PROTOCOL):
            return
        # Advisory locks can be reentrant when two in-process consumers share a
        # resource repository. A live reader on our own backend also bars recovery.
        found = repo.db.execute("""SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory'
            AND pid=pg_backend_pid() AND classid=?::oid AND objid=hashtext(?)::oid
            AND objsubid=2 AND granted AND mode='ShareLock')""", (_LOCK, identifier)).fetchone()[0]
        if found or not repo.db.execute('SELECT pg_try_advisory_xact_lock(?,hashtext(?))',
                                        (_LOCK, identifier)).fetchone()[0]:
            return
        run = writer['source_id']
        # RemoteCoordinationLease names each child from this exact frozen source,
        # with an optional dispatch round. A terminal task can still own a Pod.
        if active_child(repo, writer['scope'], run):
            return
        report.update(status='interrupted', finished_at=finished_at, error='原检查写者已退出，请显式重新检查')
        report['staging_cleanup'] = {'status': 'detached' if 'staging' in report else 'not_created',
                                     'directory_id': report['staging_directory_id']}
        from .service import encoded
        repo.db.execute('UPDATE asset_inspections SET document=? WHERE id=?', (encoded(report).decode(), identifier))
        repo.unpin('asset_inspection', identifier)


def active_child(repo, scope, run):
    return repo.db.execute("""SELECT 1 FROM sim_platform.tasks t WHERE t.scope=?
        AND starts_with(t.source_id,?) AND substr(t.source_id,length(?)+1) ~ '^(-round-[0-9]+){0,1}-worker-[0-9]+$'
        AND (t.status NOT IN ('SUCCEEDED','FAILED','CANCELLED','EXPIRED') OR EXISTS
            (SELECT 1 FROM sim_platform.task_attempts a WHERE a.task_id=t.id AND NOT a.reclaimed)) LIMIT 1""",
        (scope, run, run)).fetchone() is not None
