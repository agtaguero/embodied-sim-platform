"""Orchestrate existing RoboCasa seed streams without changing native scoring."""
from fastapi import HTTPException

from .native_streams import dispatch_streams


class RoboCasaSource:
    def __init__(self, service):
        self.service = service

    @staticmethod
    def request(selection):
        return {key: selection[key] for key in ("plan_id", "model_id", "capture")}

    def preview(self, selection):
        value = self.service.preview(self.request(selection))
        return {**value, "runnable_cases": value["requested_cases"] if value["ready"] else 0,
                "blocked_cases": 0 if value["ready"] else value["requested_cases"]}

    def create(self, selection, key):
        value = self.service.create(self.request(selection), key)
        return self.get(value["id"])

    def get(self, identifier):
        value = self.service.get(identifier)
        counts = dict.fromkeys(("succeeded", "failed", "cancelled", "running", "queued", "BLOCKED", "READY"), 0)
        counts["succeeded"] = value["scored"]
        for stream in value["streams"]:
            status = "BLOCKED" if stream["status"] == "BLOCKED" else "READY"
            counts[status] += stream["unexecuted"]
            if not stream["unexecuted"] or status == "BLOCKED":
                continue
            with self.service.ledger._connection() as db:
                row = db.execute("SELECT attempt_id FROM robocasa_attempts WHERE stream_id=? ORDER BY begin_sequence DESC LIMIT 1", (stream["stream_id"],)).fetchone()
                last = self.service.ledger._attempt(db, stream["stream_id"], row[0]) if row else None
            current = "queued" if stream["status"] == "QUEUED" else None
            if current is None and last and not last["completed"]:
                current = "running" if last["status"] == "running" else "cancelled" if last["outcome"] == "cancelled" else "failed"
            if current:
                counts["READY"] -= 1
                counts[current] += 1
        streams, size, scored = value["streams"], value["requested_cases"], value["scored"]
        active = any(stream["can_cancel"] for stream in streams)
        started = any(stream["run_id"] or stream["state"]["sequence"] for stream in streams)
        blocked = counts["BLOCKED"]
        status = ("running" if active and any(s["status"] == "RUNNING" for s in streams) else "queued" if active else
                  "succeeded" if value["status"] == "COMPLETE" else "BLOCKED" if blocked or value["reasons"] else "failed" if started else "READY")
        return {**value, "source_kind": "robocasa_native_stream", "status": status, "counts": counts, "started": started,
                "can_resume": started and any(s["can_resume"] or s["can_execute"] for s in streams),
                "runnable_cases": size - blocked if not value["reasons"] else 0,
                "blocked_cases": size if value["reasons"] else blocked, "results_complete": scored == size,
                "progress": {"completed_cases": scored, "finished_cases": scored, "successes": value["success"],
                             "denominator": size, "coverage": scored / size,
                             "success_rate": value["success"] / size if scored == size else None}}

    def verify_child(self, member):
        value = self.service._load(member["execution_id"])
        plan = self.service._bundle(value)["plan"]
        selection = member["selection"]
        if (value["plan_sha256"] != member["source"]["plan_sha256"] or plan["case_set_sha256"] != member["source"]["case_set_sha256"]
                or value["plan_id"] != member["copied_plan_id"] or value["model_id"] != selection["model_id"]
                or value["capture"] != selection["capture"]):
            raise HTTPException(409, "RoboCasa 子执行与冻结组合成员不一致")
        return value

    def _verify(self, value):
        return self.service._verify(value)

    def dispatch(self, member, operation, save, *, preflight=None):
        dispatch_streams(self.service, member, operation, save, preflight=preflight)

    def cancel(self, identifier):
        for stream in self.service.get(identifier)["streams"]:
            self.service.cancel(identifier, stream["stream_id"])
