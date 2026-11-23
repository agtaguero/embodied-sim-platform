"""Consume durable interactive requests on the orchestrator and adopt the original Pod."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import queue
import threading
import time

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from local_platform.cluster_execution.models import AttemptFenced, ClusterUnavailable
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.cluster_execution.session import CAPTURE_FINISH_TIMEOUT_SECONDS, CaptureResponseUnknown, issued_capture_command
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.generation.capture import LEASE_SECONDS
from local_platform.generation.cluster_capture import CaptureAllocation, CaptureTransport, create
from local_platform.persistence.business_queue import BusinessQueue, ControllerDetached, executing
from .capture_requests import CaptureRequests, TERMINAL


class CaptureController(CaptureRequests):
    def __init__(self, service):
        super().__init__(service)
        self.queue = BusinessQueue(self.ledger)
        self.stop = threading.Event()
        self.owner = self.thread = None

    def start(self):
        self.owner = self.queue.own_lane("capture")
        self.service._recovered = True
        self.thread = threading.Thread(target=self._run, daemon=True, name="capture-command-dispatch")
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(100)
            if self.thread.is_alive():
                raise RuntimeError("Capture command dispatcher has not exited")
            self.queue.release_lane("capture")
            self.thread = None

    def _run(self):
        limit = self.service.manager.cluster_execution.executor.configuration.dispatch_workers or 4
        pending = {}
        with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="capture-request") as pool:
            while not self.stop.is_set():
                try:
                    for identifier, future in list(pending.items()):
                        if future.done():
                            del pending[identifier]
                            future.result()
                    if len(pending) < limit:
                        item = self.queue.claim("capture", self.owner)
                        if item and item["source_id"] not in pending:
                            pending[item["source_id"]] = pool.submit(self._advance, item)
                    with self.ledger.unit_of_work(read_only=True):
                        rows = self.db.execute(
                            """SELECT w.* FROM business_work w JOIN capture_requests s ON s.id=w.source_id
                            WHERE w.lane='capture' AND s.phase NOT IN ('SUCCEEDED','FAILED','CANCELLED','EXPIRED')
                              AND (s.cancel_requested OR (s.phase <> 'RECOVERY_REQUIRED' AND w.claimed_by=%s AND
                                (s.phase='QUEUED' OR EXISTS(SELECT 1 FROM capture_commands c WHERE c.session_id=s.id
                                  AND c.state IN ('PENDING','DELIVERING','UNKNOWN')) OR
                                  clock_timestamp()>=s.last_contact_at+make_interval(secs=>%s) OR
                                  clock_timestamp()>=s.started_at+make_interval(secs=>(s.request->>'max_wall_seconds')::int))))
                            ORDER BY s.cancel_requested DESC,s.created_at""", (self.owner, LEASE_SECONDS)
                        ).fetchall()
                    for row in rows:
                        if len(pending) >= limit:
                            break
                        identifier = row["source_id"]
                        if identifier not in pending:
                            pending[identifier] = pool.submit(self._advance, row)
                except ControllerDetached:
                    return
                except Exception:
                    logging.getLogger(__name__).exception("Capture dispatch will reconcile outstanding requests")
                self.stop.wait(.1)

    def _snapshot(self, record):
        saved = {k:record[k] for k in ("summary","view","spec","recording_receipt","finish_quality",
                 "manifest_sha256","recording_sha256") if k in record}
        if record["summary"].get("mode") in {"initial_state","keyboard_control"}:
            saved["composed_spec"] = read_json(record["directory"] / "output" / "spec.json")
        transport = record["remote_capture"]
        saved.update(attempt_id=transport.handle.attempt_id, fence=transport.handle.fencing_token,
                     pod_uid=transport.handle.attempt["pod_uid"], worker_sequence=transport.sequence,
                     session=transport.session)
        return saved

    def _recover_record(self, row):
        source = row["id"]
        if source in self.service.sessions:
            return self.service.sessions[source]
        saved = row["recovery"]
        if saved is None:
            return None
        runner = RemoteWorkerRunner(self.service.manager.cluster_execution)
        attempt = self.ledger.get(saved["attempt_id"])
        if (attempt["fencing_token"] != saved["fence"] or attempt["pod_uid"] != saved["pod_uid"] or
                attempt["scope"] != "capture" or attempt["run_id"] != source):
            raise AttemptFenced("Capture recovery belongs to a superseded worker")
        transport = CaptureTransport(RemoteHandle(runner, attempt))
        transport.session, transport.sequence = saved["session"], saved["worker_sequence"]
        directory = self.service.root / source
        directory.mkdir(mode=0o700, exist_ok=True)
        record = {k:saved[k] for k in ("summary","view","spec","recording_receipt","finish_quality",
                 "manifest_sha256","recording_sha256") if k in saved}
        record.update(owned=True, remote_capture=transport,
                      execution_lease=CaptureAllocation(transport.handle, saved["summary"]["execution_capacity"]["mode"]),
                      process=None, directory=directory, responses=queue.Queue(maxsize=4),
                      started=time.monotonic()-row["age"], last_contact=time.monotonic()-row["idle"])
        if row["kind"] == "composed":
            from local_platform.composed_capture.service import stage_instance
            payload = stage_instance(self.service.composed_tasks, row["request"], source, directory/"output"/"files", resume=True)
            if payload != saved["composed_spec"]:
                raise AttemptFenced("Composed capture recovery changed its frozen instance")
            atomic_json(directory/"output"/"spec.json", payload)
        elif "spec" in saved:
            atomic_json(directory/"spec.json", saved["spec"])
        self.service.sessions[source] = record
        return record

    def _load(self, identifier):
        with self.ledger.unit_of_work(read_only=True):
            return self.db.execute(
                """SELECT *,EXTRACT(EPOCH FROM clock_timestamp()-coalesce(started_at,created_at))::float AS age,
                          EXTRACT(EPOCH FROM clock_timestamp()-coalesce(last_contact_at,created_at))::float AS idle
                   FROM capture_requests WHERE id=%s""", (identifier,)
            ).fetchone()

    def _save(self, item, phase, value, recovery, command=None, error=None):
        identifier = item["source_id"]
        with self.ledger.unit_of_work():
            row = self._session(identifier, lock=True)
            owner = self.db.execute("SELECT claimed_by FROM business_work WHERE id=%s FOR UPDATE",
                                    (item["id"],)).fetchone()
            if not owner or owner[0] not in {None, self.owner}:
                raise AttemptFenced("Capture request is owned by a different controller")
            if row["phase"] in TERMINAL:
                return
            if row["cancel_requested"] and phase not in {"CANCELLED","EXPIRED","RECOVERY_REQUIRED"}:
                return
            session_error = error if phase in TERMINAL or phase == "RECOVERY_REQUIRED" else None
            result = {**value, "revision": row["revision"], "command_queue_limit": 1}
            if phase == "RECOVERY_REQUIRED":
                result["status"] = "interrupted"
                result["reason"] = "CAPTURE_RECOVERY_REQUIRED"
            self.db.execute("""UPDATE capture_requests SET phase=%s,public_state=%s,recovery=%s,
                     initial_response=CASE WHEN %s='ACTIVE' THEN coalesce(initial_response,%s) ELSE initial_response END,
                     started_at=coalesce(started_at,clock_timestamp()-make_interval(secs=>%s)),
                     last_contact_at=coalesce(last_contact_at,clock_timestamp()),
                     error_status=%s,error_detail=%s WHERE id=%s""",
                     (phase, Jsonb(result), Jsonb(recovery) if recovery is not None else None,
                      phase, Jsonb(result), max(0, time.monotonic()-self.service.sessions.get(identifier, {}).get("started", time.monotonic())),
                      session_error[0] if session_error else None, session_error[1] if session_error else None, identifier))
            if command:
                self.db.execute("UPDATE capture_commands SET state=%s,response=%s,error_status=%s,error_detail=%s "
                                "WHERE session_id=%s AND command_id=%s", ("REJECTED" if error else "DONE", Jsonb(result),
                                error[0] if error else None, error[1] if error else None, identifier, command["command_id"]))
            if phase in TERMINAL:
                self.db.execute("UPDATE capture_commands SET state='REJECTED',error_status=409,error_detail='SESSION_TERMINATED' "
                                "WHERE session_id=%s AND state IN ('PENDING','DELIVERING','UNKNOWN')", (identifier,))

    def _command(self, identifier, worker_sequence, cancel):
        with self.ledger.unit_of_work():
            row = self.db.execute("""SELECT *,extract(epoch FROM clock_timestamp()-created_at)::float AS age
                FROM capture_commands WHERE session_id=%s AND state IN ('PENDING','DELIVERING','UNKNOWN')
                AND ((request->>'operation'='cancel')=%s) ORDER BY sequence LIMIT 1 FOR UPDATE""", (identifier, cancel)).fetchone()
            if row:
                sequence = row["worker_sequence"] or worker_sequence + 1
                self.db.execute("UPDATE capture_commands SET state='DELIVERING',worker_sequence=%s "
                                "WHERE session_id=%s AND command_id=%s", (sequence, identifier, row["command_id"]))
                row["worker_sequence"] = sequence
            return row

    def _advance(self, work):
        identifier = work["source_id"]
        row = self._load(identifier)
        if row["cancel_requested"]:
            with self.ledger.unit_of_work():
                # The exclusive lane remains held while this controller adopts a stopped request.
                self.db.execute("UPDATE business_work SET claimed_by=%s WHERE id=%s AND state='CANCELLING' "
                                "AND claimed_by IS DISTINCT FROM %s", (self.owner, work["id"], self.owner))
        if row["phase"] in TERMINAL:
            return
        command = None
        with executing(work["id"], self.owner):
            try:
                record = self._recover_record(row)
                if record is None and not row["cancel_requested"]:
                    identity = (identifier, self.token(identifier))
                    if row["kind"] == "composed":
                        value = self.service._create_initial_state(row["request"], identity=identity)
                    else:
                        value = create(self.service, row["request"], identity=identity)
                    value.pop("token", None)
                    self._save(work, "ACTIVE", value, self._snapshot(self.service.sessions[identifier]))
                    return
                sequence = record["remote_capture"].sequence if record else 0
                command = self._command(identifier, sequence, row["cancel_requested"])
                recovering_finish = bool(command and command["state"] in {"DELIVERING","UNKNOWN"}
                    and command["request"]["operation"] == "finish" and command["age"] < CAPTURE_FINISH_TIMEOUT_SECONDS+5)
                if row["cancel_requested"] or (record and (row["age"] >= row["request"]["max_wall_seconds"]
                                                           or row["idle"] >= LEASE_SECONDS and not recovering_finish)):
                    cancelled = row["cancel_requested"]
                    if record:
                        self.service._end(record, "cancelled" if cancelled else "expired",
                                          "operator_cancelled" if cancelled else "capture_deadline_or_disconnect")
                    else:
                        with self.ledger.unit_of_work(read_only=True):
                            outstanding = self.db.execute("SELECT 1 FROM tasks t JOIN task_attempts a ON t.id=a.task_id "
                                "WHERE t.parent_work_id=%s AND NOT a.reclaimed", (work["id"],)).fetchone()
                            if outstanding:
                                return
                    value = self.service._public(record) if record else {"id":identifier,"status":"cancelled"}
                    self._save(work, "CANCELLED" if cancelled else "EXPIRED", value, None, command)
                    return
                if command is None:
                    return
                ctx = issued_capture_command.set({"id":command["command_id"],"sequence":command["worker_sequence"],
                                                  "replayed":command["state"] != "PENDING",
                                                  "recovering_finish":recovering_finish})
                try:
                    body = command["request"]
                    value = self.service.command(identifier, self.token(identifier), body["operation"], body.get("input"))
                finally:
                    issued_capture_command.reset(ctx)
                phase = {"saved":"SUCCEEDED","rejected":"SUCCEEDED","failed":"FAILED","expired":"EXPIRED",
                         "cancelled":"CANCELLED","interrupted":"RECOVERY_REQUIRED"}.get(value["status"], "ACTIVE")
                self._save(work, phase, value, self._snapshot(record) if phase == "ACTIVE" else None, command)
            except CaptureResponseUnknown:
                with self.ledger.unit_of_work():
                    self.db.execute("UPDATE capture_commands SET state='UNKNOWN' WHERE session_id=%s AND command_id=%s",
                                    (identifier, command["command_id"]))
            except (ControllerDetached, ClusterUnavailable):
                raise
            except (HTTPException, AttemptFenced, ValueError, RuntimeError) as exc:
                status, message = (exc.status_code, str(exc.detail)) if isinstance(exc, HTTPException) else (409, str(exc))
                record = self.service.sessions.get(identifier)
                active = command and record and record.get("owned") and (status == 422 or (status == 409 and
                    record["summary"].get("mode") == "initial_state" and command["request"]["operation"] in {"step","finish"}))
                phase = "ACTIVE" if active else "RECOVERY_REQUIRED" if record and record.get("owned") else "FAILED"
                value = self.service._public(record) if record else {"id":identifier, "status":"failed"}
                self._save(work, phase, value, self._snapshot(record) if record and record.get("remote_capture") and record.get("owned") else row["recovery"],
                           command, (status,message[:800]))
