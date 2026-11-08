"""Durable enqueue intents shared by native sources; no scoring semantics."""


def dispatch_streams(service, member, operation, save, *, preflight=None):
    """Each stream has its own durable intent before enqueue, including replay."""
    intent = member["dispatch"]
    if not intent or intent["operation_id"] != operation["id"]:
        intent = {"operation_id": operation["id"], "action": operation["kind"], "streams": {}, "complete": False}
        member["dispatch"] = intent
        save()
    for stream in service.get(member["execution_id"])["streams"]:
        sid = stream["stream_id"]
        unit = intent["streams"].get(sid)
        if unit and unit["complete"]:
            continue
        latest = service._latest(sid)
        current = latest["run_id"] if latest else None
        if unit is None:
            action = "execute" if stream["can_execute"] else "resume" if operation["kind"] == "resume" and stream["can_resume"] else None
            unit = {"before_run_id": current, "action": action, "complete": False}
            intent["streams"][sid] = unit
            save()
        if unit["action"] and current == unit["before_run_id"]:
            service.enqueue(member["execution_id"], sid, member["selection"]["native_budget"],
                            resume=unit["action"] == "resume", _preflight=preflight)
        unit["complete"] = True
        save()
    intent["complete"] = True
    save()
