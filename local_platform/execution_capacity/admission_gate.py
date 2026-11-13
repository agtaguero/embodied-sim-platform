"""Optional host resource watchdog heartbeat; gates work, never HTTP reads."""
import json
import math
import os
from pathlib import Path
import time


class AdmissionGate:
    def __init__(self):
        configured = os.environ.get("SIM_PLATFORM_EXECUTION_GATE")
        self.path = Path(configured) if configured else None

    def snapshot(self):
        if self.path is None:
            return {"enabled": False, "allowed": True, "reason": None}
        try:
            with self.path.open() as stream:
                record = json.loads(stream.read(8193))
            updated = record["monotonic"]
            if (type(updated) not in (int, float) or not math.isfinite(updated)
                    or not 0 <= time.monotonic() - updated <= 10
                    or type(record["allowed"]) is not bool):
                raise ValueError("Invalid or expired heartbeat")
            allowed = record["allowed"]
            reason = None if allowed else str(record.get("reason") or "Host resources unavailable")[:512]
        except (OSError, ValueError, TypeError, KeyError):
            allowed, reason = False, "Host resource watchdog heartbeat unavailable or expired"
        return {"enabled": True, "allowed": allowed, "reason": reason}
