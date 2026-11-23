"""Public capture admission, session authentication and durable command receipts."""
from __future__ import annotations

from hashlib import sha256
import hmac
import time
from uuid import UUID, uuid4

from fastapi import Header, HTTPException
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from local_platform.native.content import canonical
from local_platform.generation.capture_models import CaptureRequest
from local_platform.persistence.business_queue import admission_errors

TERMINAL = {"SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED"}
PUBLIC_COLUMNS = "id,kind,request_sha,phase,public_state,initial_response,cancel_requested,revision,last_sequence,error_status,error_detail"


class CaptureRequests:
    durable_commands = True

    def __init__(self, service):
        self.service = service
        self.ledger = service.manager.cluster_execution.executor.store
        self.db = self.ledger.db

    def token(self, identifier):
        with self.ledger.unit_of_work(read_only=True):
            seed = self.db.execute("SELECT secret FROM capture_token_key WHERE singleton").fetchone()[0]
        return hmac.new(seed, identifier.encode(), sha256).hexdigest()

    def options(self):
        return {**self.service.options(), "async_creation": True}

    def _session(self, identifier, *, lock=False):
        row = self.db.execute("SELECT " + PUBLIC_COLUMNS + " FROM capture_requests WHERE id=%s" +
                              (" FOR UPDATE" if lock else ""), (identifier,)).fetchone()
        if row is None:
            raise HTTPException(404, "采集会话不存在")
        return row

    def _authorize(self, identifier, token):
        if not isinstance(token, str) or not hmac.compare_digest(self.token(identifier), token):
            raise HTTPException(403, "采集会话凭证不匹配")

    @staticmethod
    def _public(row):
        data = row["public_state"] or {"id": row["id"], "status": row["phase"].lower()}
        if row["error_detail"] and row["phase"] in TERMINAL and not data.get("reason"):
            data = {**data, "reason": row["error_detail"]}
        return {**data, "revision": row["revision"], "command_queue_limit": 1}

    def get(self, capture_id, token):
        with self.ledger.unit_of_work(read_only=True):
            row = self._session(capture_id)
            self._authorize(capture_id, token)
            return self._public(row)

    def create(self, request, *, key=None, kind="recipe", respond_async=False, resume_id=None):
        key = key or str(uuid4())
        if not 1 <= len(key) <= 128:
            raise HTTPException(422, "幂等键长度应为 1–128")
        request_sha = sha256(canonical(request)).hexdigest()
        with admission_errors(), self.ledger.unit_of_work():
            self.db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,4117))", (kind + ":" + key,))
            row = self.db.execute("SELECT id,request_sha FROM capture_requests WHERE kind=%s AND request_key=%s",
                                  (kind, key)).fetchone()
            if resume_id is not None and (row is None or row["id"] != resume_id):
                raise HTTPException(409, "CAPTURE_RECEIPT_CHANGED")
            if row and row["request_sha"] != request_sha:
                raise HTTPException(409, "IDEMPOTENCY_CONFLICT")
            if row:
                identifier = row["id"]
            else:
                identifier = "cap-" + uuid4().hex
                self.db.execute("INSERT INTO capture_requests(id,kind,request_key,request_sha,request) "
                                "VALUES(%s,%s,%s,%s,%s)", (identifier, kind, key, request_sha, Jsonb(request)))
            if respond_async:
                current = self._session(identifier)
                return {**self._public(current), "token": self.token(identifier), "request_key": key}
        # The compatibility route returns the original first view. A lost connection
        # leaves the committed command and its queue deadline intact on every replica.
        deadline = time.monotonic() + min(120, request["max_wall_seconds"] + 30)
        while time.monotonic() < deadline:
            with self.ledger.unit_of_work(read_only=True):
                row = self._session(identifier)
                if row["initial_response"]:
                    return {**row["initial_response"], "token": self.token(identifier)}
                if row["error_status"]:
                    headers = {"Idempotency-Status": "terminal"} if row["phase"] in TERMINAL else None
                    raise HTTPException(row["error_status"], row["error_detail"], headers=headers)
                if row["public_state"]:
                    return {**self._public(row), "token": self.token(identifier)}
            time.sleep(.05)
        raise HTTPException(503, {"message": "采集会话仍在等待，可用原幂等键查询接单结果", "id": identifier})

    def create_initial_state(self, request, *, key=None):
        return self.create(request, key=key, kind="composed")

    def command(self, capture_id, token, operation, packet=None, *, key=None, expected_revision=None):
        if operation not in {"cancel", "heartbeat", "finish", "step"}:
            raise HTTPException(422, "未知采集操作")
        try:
            command_id = str(UUID(key)) if key is not None else str(uuid4())
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, "采集命令幂等键需要 UUID") from exc
        body = {"operation": operation, **({"input": packet} if operation == "step" else {})}
        with self.ledger.unit_of_work():
            row = self._session(capture_id, lock=True)
            self._authorize(capture_id, token)
            prev = self.db.execute("SELECT expected_revision,request FROM capture_commands "
                                   "WHERE session_id=%s AND command_id=%s", (capture_id, command_id)).fetchone()
            if prev:
                if canonical(prev["request"]) != canonical(body) or expected_revision is not None and prev["expected_revision"] != expected_revision:
                    raise HTTPException(409, "IDEMPOTENCY_CONFLICT")
            else:
                if row["phase"] in TERMINAL:
                    if operation == "cancel":
                        return self._public(row)
                    raise HTTPException(409, "采集会话已结束")
                if row["phase"] == "RECOVERY_REQUIRED" and operation != "cancel":
                    raise HTTPException(409, "CAPTURE_RECOVERY_REQUIRED")
                if expected_revision is not None and row["revision"] != expected_revision:
                    raise HTTPException(409, "CAPTURE_REVISION_CHANGED")
                if operation == "cancel":
                    self.db.execute("UPDATE capture_requests SET cancel_requested=true WHERE id=%s", (capture_id,))
                elif row["cancel_requested"] or self.db.execute("SELECT 1 FROM capture_commands WHERE session_id=%s "
                        "AND state IN ('PENDING','DELIVERING','UNKNOWN')", (capture_id,)).fetchone():
                    raise HTTPException(409, "CAPTURE_COMMAND_IN_PROGRESS")
                sequence = row["last_sequence"] + 1
                self.db.execute("INSERT INTO capture_commands(session_id,command_id,sequence,expected_revision,request) "
                                "VALUES(%s,%s,%s,%s,%s)", (capture_id, command_id, sequence, row["revision"], Jsonb(body)))
                self.db.execute("UPDATE capture_requests SET last_sequence=%s,revision=revision+1,"
                                "last_contact_at=clock_timestamp() WHERE id=%s", (sequence, capture_id))
        deadline = time.monotonic() + (90 if operation == "finish" else 45)
        while time.monotonic() < deadline:
            with self.ledger.unit_of_work(read_only=True):
                command = self.db.execute("SELECT state,response,error_status,error_detail FROM capture_commands "
                                          "WHERE session_id=%s AND command_id=%s", (capture_id, command_id)).fetchone()
                if command["state"] == "DONE":
                    return command["response"]
                if command["state"] == "REJECTED":
                    raise HTTPException(command["error_status"], command["error_detail"])
            time.sleep(.05)
        raise HTTPException(503, {"message": "采集命令结果待核对，请使用同一命令 ID", "command_id": command_id})


def mount_capture_requests(app, service):
    @app.post("/api/capture-requests", status_code=202)
    def admit(request: CaptureRequest, idempotency_key: str = Header(), resume_id: str | None = None):
        value = service.create(request.model_dump(), key=idempotency_key, respond_async=True, resume_id=resume_id)
        return JSONResponse(value, status_code=202, headers={
            "Location": "/api/capture-sessions/" + value["id"], "Cache-Control": "no-store"})
