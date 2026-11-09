"""Read historical RoboCasa v2 streams; new execution is retired."""

class RoboCasaSource:
    def __init__(self, service):
        self.service = service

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
                "can_resume": False, "retired": True,
                "runnable_cases": size - blocked if not value["reasons"] else 0,
                "blocked_cases": size if value["reasons"] else blocked, "results_complete": scored == size,
                "progress": {"completed_cases": scored, "finished_cases": scored, "successes": value["success"],
                             "denominator": size, "coverage": scored / size,
                             "success_rate": value["success"] / size if scored == size else None}}

    def cancel(self, identifier):
        for stream in self.service.get(identifier)["streams"]:
            self.service.cancel(identifier, stream["stream_id"])
