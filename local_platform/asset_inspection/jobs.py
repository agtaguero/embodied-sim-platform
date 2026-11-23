"""Durable UI requests for native asset inspection on the cluster."""
from __future__ import annotations

from hashlib import sha256
from queue import Queue
from uuid import uuid4

from fastapi import HTTPException

from local_platform.cluster_execution.models import AttemptFenced, document_digest
from local_platform.persistence.business_queue import admission_errors, with_dispatch_receipt
from local_platform.worker_resources import DispatchPool


class InspectionJobs:
    lane = "asset-inspection"

    def __init__(self, service):
        self.service = service
        self.repo = service.repo
        self.queue = Queue()
        self.pool = None

    def profile(self):
        return self.service.capacity.cluster_execution.executor.resolve_profile("asset_inspection", "cli.resource_inspection")

    def start(self):
        self.pool = DispatchPool(self.queue, self.execute, self.service.capacity, self.service.stop,
                                 "asset-inspection", business_lane=self.lane).start()

    def submit(self, resource_id, version_id, steps, key):
        with admission_errors():
            report = self._admit(resource_id, version_id, steps, key)
        return with_dispatch_receipt(report, self.service.capacity, self.lane)

    def _admit(self, resource_id, version_id, steps, key):
        if key is not None and not (0 < len(key) <= 128):
            raise HTTPException(422, "幂等键须为 1 到 128 个字符")
        identifier = "inspection-" + (sha256(key.encode()).hexdigest() if key is not None else uuid4().hex)
        with self.repo.transaction():
            record, report = self.service.initial_report(resource_id, version_id, steps)
            identity = document_digest([report["resource"], steps])
            previous = self.repo.db.execute(
                "SELECT request_sha,document FROM sim_platform.asset_inspection_requests WHERE id=?", (identifier,)
            ).fetchone()
            if previous:
                if previous[0] != identity:
                    raise HTTPException(409, "同一幂等键已用于不同的检查参数或资源版本")
                return previous[1]
            try:
                profile = self.profile()
            except ValueError as error:
                raise HTTPException(422, "当前资源池未配置原生资产检查能力") from error
            report.update(id=identifier, status="queued")
            from .service import encoded
            self.repo.db.execute("""INSERT INTO sim_platform.asset_inspection_requests
                (id,version_id,request_sha,profile_sha,document) VALUES(?,?,?,?,?::jsonb)""",
                (identifier, record["version_id"], identity, profile.sha256, encoded(report).decode()))
            self.repo.pin("inspection_request", identifier, version_id)
        return report

    def get(self, resource_id, version_id, identifier):
        with self.repo.lock:
            row = self.repo.db.execute(
                "SELECT document FROM sim_platform.asset_inspection_requests WHERE id=? AND version_id=?",
                (identifier, version_id),
            ).fetchone()
        if not row or row[0]["resource"]["resource_id"] != resource_id:
            raise HTTPException(404, "检查请求不存在")
        return with_dispatch_receipt(row[0], self.service.capacity, self.lane)

    def recent(self, version_id):
        with self.repo.lock:
            rows = self.repo.db.execute("""SELECT document FROM sim_platform.asset_inspection_requests
                WHERE version_id=? ORDER BY created_at DESC,id DESC LIMIT 10""", (version_id,)).fetchall()
        return [r[0] for r in rows]

    def execute(self, identifier):
        with self.repo.transaction():
            row = self.repo.db.execute("""UPDATE sim_platform.asset_inspection_requests
                SET phase='ACTIVE',document=jsonb_set(document,'{status}','"running"')
                WHERE id=? AND phase IN ('QUEUED','ACTIVE') RETURNING profile_sha,document""",(identifier,)).fetchone()
        if not row:
            return
        expected, pending = row
        ref = pending["resource"]
        try:
            if self.profile().sha256 != expected:
                raise HTTPException(409, "原生检查的能力镜像或配置已改变，请重新提交")
            self.service.inspect(ref["resource_id"], ref["version_id"], pending["physics"]["requested_steps"],
                                 request_id=identifier)
        except (HTTPException, ValueError, OSError) as error:
            # The native inspection handles worker diagnoses. Failures before its
            # publication transaction still need to complete the admitted request.
            from .service import now
            pending.update(status="failed", finished_at=now(),
                           error=str(error.detail if isinstance(error, HTTPException) else error)[:1200])
            with self.repo.transaction():
                self.finish(identifier, pending)

    def finish(self, identifier, report):
        """Called inside the same fenced domain transaction as geometry and its real report."""
        from .service import encoded
        result = dict(report, id=identifier)
        if report["id"] != identifier:
            result["report_id"] = report["id"]
        phase = "SUCCEEDED" if report["status"] == "completed" else "FAILED"
        found = self.repo.db.execute("""UPDATE sim_platform.asset_inspection_requests
            SET document=?::jsonb,phase=? WHERE id=? AND phase='ACTIVE' RETURNING id""",
            (encoded(result).decode(), phase, identifier)).fetchone()
        if not found:
            raise AttemptFenced("The inspection request left its active dispatch round")
        self.repo.unpin("inspection_request", identifier)
