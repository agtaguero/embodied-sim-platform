"""Historical v2 evidence adapter; new execution is retired."""

class RoboTwinSource:
    def __init__(self, service):
        self.service = service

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
                "started": started, "can_resume": False, "retired": True,
                "runnable_cases": size - blocked if not value["reasons"] else 0,
                "blocked_cases": size if value["reasons"] else blocked, "results_complete": scored == size,
                "progress": {"completed_cases": scored, "finished_cases": scored,
                    "successes": value["success"], "denominator": size, "coverage": scored / size,
                    "success_rate": value["success"] / size if scored == size else None}}

    def cancel(self, identifier):
        for stream in self.service.get(identifier)["streams"]:
            self.service.cancel(identifier, stream["stream_id"])
