"""Durable UI requests for native asset inspection on the cluster."""
from __future__ import annotations

from hashlib import sha256
import json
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
        self.services = {service.inspection_type: service}
        self.repo = service.repo
        self.queue = Queue()
        self.pool = None

    def profile(self):
        scope, handler = ("scene_inspection", "cli.scene_composition") if self.service.inspection_type == "scene" else ("asset_inspection", "cli.resource_inspection")
        return self.service.capacity.cluster_execution.executor.resolve_profile(scope, handler)

    def start(self):
        self.pool = DispatchPool(self.queue, self.execute, self.service.capacity, self.service.stop,
                                 "asset-inspection", business_lane=self.lane).start()

    _read = """SELECT q.request_sha,q.document,a.document FROM sim_platform.asset_inspection_requests q
               LEFT JOIN asset_inspections a ON a.id=q.document->>'report_id' AND a.version_id=q.version_id"""

    @staticmethod
    def _compact(receipt):
        # The idempotency key remains bound after the full diagnostic leaves
        # the ten-entry history. Do not return a URL for retired geometry.
        fields = ('id', 'report_id', 'resource', 'format', 'inspection_type', 'created_at', 'finished_at', 'status',
                  'error', 'task_execution', 'settings')
        value = {key: receipt[key] for key in fields if key in receipt}
        for stage, keys in (('engine_load', ('status',)), ('physics', ('status', 'requested_steps', 'completed_steps', 'finite'))):
            value[stage] = {k: receipt[stage][k] for k in keys if k in receipt.get(stage, {})}
        if receipt.get('geometry'):
            value['geometry'] = {k: receipt['geometry'][k] for k in ('sha256', 'byte_count') if k in receipt['geometry']}
        return value

    def _view(self, row):
        receipt, report = row[1], row[2]
        if not receipt.get('report_id'):
            return receipt
        if report is not None:
            return dict(json.loads(report), id=receipt['id'], report_id=receipt['report_id'])
        return dict(self._compact(receipt), archived=True)

    def submit(self, resource_id, version_id, steps, key, *, settings=None):
        with admission_errors():
            report = self._admit(resource_id, version_id, steps, key, settings)
        return with_dispatch_receipt(report, self.service.capacity, self.lane)

    def _admit(self, resource_id, version_id, steps, key, settings=None):
        if key is not None and not (0 < len(key) <= 128):
            raise HTTPException(422, "幂等键须为 1 到 128 个字符")
        prefix = "scene-inspection-" if self.service.inspection_type == "scene" else "inspection-"
        identifier = prefix + (sha256(key.encode()).hexdigest() if key is not None else uuid4().hex)
        with self.repo.transaction():
            record, report = self.service.initial_report(resource_id, version_id, steps, settings)
            identity = document_digest([report["resource"], steps] + ([settings] if settings is not None else []))
            previous = self.repo.db.execute(self._read + " WHERE q.id=?", (identifier,)).fetchone()
            if previous:
                if previous[0] != identity:
                    raise HTTPException(409, "同一幂等键已用于不同的检查参数或资源版本")
                return self._view(previous)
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
                self._read + " WHERE q.id=? AND q.version_id=?",
                (identifier, version_id),
            ).fetchone()
        if (not row or row[1]["resource"]["resource_id"] != resource_id
                or row[1].get("inspection_type", "asset") != self.service.inspection_type):
            raise HTTPException(404, "检查请求不存在")
        return with_dispatch_receipt(self._view(row), self.service.capacity, self.lane)

    def cancel(self, resource_id, version_id, identifier):
        with self.repo.transaction():
            self.repo.db.execute("SELECT sim_platform.cancel_inspection_request(?,?,?,?)",
                                 (identifier, resource_id, version_id, self.service.inspection_type))
        return self.get(resource_id, version_id, identifier)

    def recent(self, version_id):
        with self.repo.lock:
            rows = self.repo.db.execute(self._read + " WHERE q.version_id=? ORDER BY q.created_at DESC,q.id DESC LIMIT 10",
                                        (version_id,)).fetchall()
        return [self._view(row) for row in rows]

    def execute(self, identifier):
        with self.repo.transaction():
            row = self.repo.db.execute("""UPDATE sim_platform.asset_inspection_requests
                SET phase='ACTIVE',document=jsonb_set(document,'{status}','"running"')
                WHERE id=? AND phase IN ('QUEUED','ACTIVE') RETURNING profile_sha,document""",(identifier,)).fetchone()
        if not row:
            return
        expected, pending = row
        ref = pending["resource"]
        service = self.services[pending.get("inspection_type", "asset")]
        try:
            if service.jobs.profile().sha256 != expected:
                raise HTTPException(409, "原生检查的能力镜像或配置已改变，请重新提交")
            settings = {"seed": pending["settings"]["seed"]} if service.inspection_type == "scene" else None
            service.inspect(ref["resource_id"], ref["version_id"], pending["physics"]["requested_steps"],
                            settings=settings, request_id=identifier)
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
            result = self._compact(result)
        phase = "SUCCEEDED" if report["status"] == "completed" else "FAILED"
        found = self.repo.db.execute("""UPDATE sim_platform.asset_inspection_requests
            SET document=?::jsonb,phase=? WHERE id=? AND phase='ACTIVE' RETURNING id""",
            (encoded(result).decode(), phase, identifier)).fetchone()
        if not found:
            raise AttemptFenced("The inspection request left its active dispatch round")
        self.repo.unpin("inspection_request", identifier)
        # Older deployments copied the entire report into the request. The
        # report table is authoritative while it exists; compact these copies
        # gradually in controller transactions without invalidating their keys.
        legacy = self.repo.db.execute("""SELECT id,document FROM sim_platform.asset_inspection_requests
            WHERE version_id=? AND phase IN ('SUCCEEDED','FAILED') AND jsonb_exists(document,'report_id')
            AND jsonb_exists(document,'limitations') ORDER BY created_at,id LIMIT 16""",
            (report['resource']['version_id'],)).fetchall()
        for row in legacy:
            self.repo.db.execute('UPDATE sim_platform.asset_inspection_requests SET document=?::jsonb WHERE id=?',
                                 (encoded(self._compact(row[1])).decode(), row[0]))
