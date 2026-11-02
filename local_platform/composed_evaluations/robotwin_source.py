"""Thin orchestration adapter; native worker, ledger and budgets stay authoritative."""
from fastapi import HTTPException

from ..robotwin_execution.service import read_file


class RoboTwinSource:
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
        streams = value["streams"]
        size, scored = value["requested_cases"], value["scored"]
        counts = dict.fromkeys(("succeeded", "failed", "cancelled", "running", "queued", "BLOCKED", "READY"), 0)
        counts["succeeded"] = scored
        for stream in streams:
            if stream["status"] == "BLOCKED":
                counts["BLOCKED"] += stream["unexecuted"]
                continue
            counts["READY"] += stream["unexecuted"]
            if not stream["unexecuted"]:
                continue
            # A stopped stream does not make every untouched slot an error.
            with self.service.ledger._connection() as db:
                last = db.execute("SELECT status,outcome,slot_index FROM robotwin_admission_attempts WHERE stream_id=? ORDER BY candidate_seed DESC,attempt DESC LIMIT 1", (stream["stream_id"],)).fetchone()
            status = "queued" if stream["status"] == "QUEUED" else None
            if status is None and last and last["slot_index"] == stream["scored"]:
                status = ("running" if last["status"] == "running" else
                          "cancelled" if last["outcome"] == "cancelled" else "failed" if last["status"] == "interrupted" else None)
            if status:
                counts["READY"] -= 1
                counts[status] += 1
        active = any(stream["can_cancel"] for stream in streams)
        blocked = sum(stream["unexecuted"] for stream in streams if stream["status"] == "BLOCKED")
        started = any(stream["run_id"] or stream["scored"] or stream["rejected"] for stream in streams)
        status = ("running" if active and any(s["status"] == "RUNNING" for s in streams) else "queued" if active else
                  "succeeded" if value["status"] == "COMPLETE" else "BLOCKED" if blocked or value["reasons"] else "failed" if started else "READY")
        return {**value, "source_kind": "robotwin_native", "status": status, "counts": counts,
                "started": started, "can_resume": any(s["can_resume"] or s["can_execute"] for s in streams) and started,
                "runnable_cases": size - blocked if not value["reasons"] else 0,
                "blocked_cases": size if value["reasons"] else blocked, "results_complete": scored == size,
                "progress": {"completed_cases": scored, "finished_cases": scored,
                    "successes": value["success"], "denominator": size, "coverage": scored / size,
                    "success_rate": value["success"] / size if scored == size else None}}

    def verify_child(self, member):
        value = self.service._load(member["execution_id"])
        plan = read_file(value["plan_reference"]["path"], expected=value["plan_reference"]["sha256"])
        expected = {**self.request(member["selection"]), "plan_id": member["copied_plan_id"], "name": None}
        if (value["plan_sha256"] != member["source"]["plan_sha256"] or plan["case_set_sha256"] != member["source"]["case_set_sha256"]
                or value["request"] != expected):
            raise HTTPException(409, "双臂子执行与冻结组合成员不一致")
        # Current qualification/runtime availability is checked separately by
        # preflight, so explicit partial dispatch can retain unavailable members.
        return value

    def _verify(self, value):
        self.service._verify(value)

    def dispatch(self, member, operation, save):
        """Each stream has its own durable intent before enqueue, including replay."""
        intent = member["dispatch"]
        if not intent or intent["operation_id"] != operation["id"]:
            intent = {"operation_id": operation["id"], "action": operation["kind"], "streams": {}, "complete": False}
            member["dispatch"] = intent
            save()
        for stream in self.service.get(member["execution_id"])["streams"]:
            sid = stream["stream_id"]
            unit = intent["streams"].get(sid)
            if unit and unit["complete"]:
                continue
            latest = self.service._latest(sid)
            current = latest["run_id"] if latest else None
            if unit is None:
                action = "execute" if stream["can_execute"] else "resume" if operation["kind"] == "resume" and stream["can_resume"] else None
                unit = {"before_run_id": current, "action": action, "complete": False}
                intent["streams"][sid] = unit
                save()
            if unit["action"] and current == unit["before_run_id"]:
                self.service.enqueue(member["execution_id"], sid, member["selection"]["native_budget"], resume=unit["action"] == "resume")
            unit["complete"] = True
            save()
        intent["complete"] = True
        save()

    def cancel(self, identifier):
        for stream in self.service.get(identifier)["streams"]:
            self.service.cancel(identifier, stream["stream_id"])
