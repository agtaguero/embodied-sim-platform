"""Durable official export and native acceptance on the controller's business queue."""
import logging
from queue import Queue
from threading import Event
from uuid import uuid4

from fastapi import HTTPException

from local_platform.execution_errors import AttemptFenced, VersionReadUnavailable
from local_platform.native.content import digest
from local_platform.persistence.business_queue import admission_errors, notify_submission
from local_platform.persistence.controller_lease import ControllerTermLost
from local_platform.worker_resources import DispatchPool


class NativeExportRegistrations:
    lane = "native-export"
    columns = "id,job_id,phase AS status,error,error_status"

    def __init__(self, service, store):
        self.service, self.store = service, store
        self.capacity = service.manager.compute_lock
        self.stop, self.wake = Event(), Queue()
        self.pool = None

    def start(self):
        self.stop.clear()
        self.pool = DispatchPool(self.wake, self.execute, self.capacity, self.stop, self.lane,
                                 business_lane=self.lane).start()

    def close(self):
        if self.pool is not None:
            self.pool.close(timeout=75)
            self.pool = None

    def current(self, job_id):
        with self.store.unit_of_work(read_only=True):
            row = self.store.db.execute(f"""SELECT {self.columns} FROM native_export_registrations
                WHERE job_id=%s ORDER BY created_at DESC,id DESC LIMIT 1""", (job_id,)).fetchone()
        return dict(row) if row else None

    def submit(self, job_id, key):
        self.service.validation_job(job_id)
        identifier = "vexport-" + digest([job_id, key or uuid4().hex])
        with admission_errors(), self.store.unit_of_work():
            db = self.store.db
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,3612))", (job_id,))
            row = db.execute(f"""SELECT {self.columns} FROM native_export_registrations
                WHERE job_id=%s AND (id=%s OR phase IN ('QUEUED','ACTIVE','SUCCEEDED'))
                ORDER BY (id=%s) DESC LIMIT 1""", (job_id, identifier, identifier)).fetchone()
            if row is None:
                row = db.execute(f"""INSERT INTO native_export_registrations(id,job_id) VALUES(%s,%s)
                    RETURNING {self.columns}""", (identifier, job_id)).fetchone()
        if row["status"] == "QUEUED":
            notify_submission(self.wake, row["id"], self.capacity)
        return dict(row)

    def cancel(self, job_id, identifier):
        with self.store.unit_of_work():
            db = self.store.db
            db.execute("SELECT cancel_native_export(%s,%s)", (identifier, job_id))
            row = db.execute(f"SELECT {self.columns} FROM native_export_registrations WHERE id=%s AND job_id=%s",
                             (identifier, job_id)).fetchone()
            if row is None:
                raise HTTPException(404, "导出登记不存在")
            return dict(row)

    def execute(self, identifier):
        with self.store.unit_of_work():
            row = self.store.db.execute("""UPDATE native_export_registrations SET phase='ACTIVE'
                WHERE id=%s AND phase IN ('QUEUED','ACTIVE') RETURNING job_id""", (identifier,)).fetchone()
        if row is None:
            return
        try:
            self.service.finalize_native_validation(row["job_id"], registration_id=identifier)
        except ControllerTermLost:
            raise
        except Exception as error:
            status = error.status_code if isinstance(error, HTTPException) else 500
            reason = str(error.detail)[:1000] if isinstance(error, HTTPException) else "官方导出登记失败"
            if isinstance(error, VersionReadUnavailable):
                status, reason = 503, "暂时无法读取已封存的对象版本，请重试"
            if not isinstance(error, HTTPException):
                logging.getLogger(__name__).exception("Native export %s failed", identifier)
            with self.store.unit_of_work():
                self.store.db.execute("""UPDATE native_export_registrations SET phase='FAILED',error=%s,
                    error_status=%s,finished_at=clock_timestamp() WHERE id=%s AND phase='ACTIVE'""",
                    (reason, status, identifier))

    def complete(self, identifier, job_id):
        # Same connection and transaction as the immutable proof and job summary.
        row = self.service.records.database.db.execute("""UPDATE native_export_registrations
            SET phase='SUCCEEDED',finished_at=clock_timestamp()
            WHERE id=%s AND job_id=%s AND phase='ACTIVE' RETURNING id""", (identifier, job_id)).fetchone()
        if row is None:
            raise AttemptFenced("官方导出登记的控制器已失去执行权")
