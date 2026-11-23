"""A single native simulator capture session, owned by a parent control plane.

Only explicit deadman-enabled packets advance physics. No cached input is
repeated, even if a browser disappears while a key remains pressed.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import select
import signal
import sys


from .capture_input import CaptureLimit
from local_platform.data_assets.dataset import read_json


def verify_capture_runtime(spec):
    from .capture_identity import code_identity
    from .worker import verify_runtime
    verify_runtime(spec)
    if spec.get("capture_code_sha256") != code_identity(spec.get("recipe", {}).get("capture_backend", "portable")):
        raise ValueError("Capture implementation changed; create a new session")



def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    # Kill the worker if the control plane exits abruptly; closing stdin is also
    # detected. Parent PID check closes the race between fork and prctl.
    if sys.platform == "linux":
        parent = os.getppid()
        declared = os.environ.get("SIM_PLATFORM_CAPTURE_PARENT_PID")
        expected = int(declared) if declared is not None else parent
        # A Pod's worker can launch us as PID 1. Only its explicit declaration
        # distinguishes that case from an already orphaned standalone child.
        if (expected < 1 or expected != parent or (declared is None and parent == 1)
                or ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) != 0
                or os.getppid() != expected):
            raise RuntimeError("Could not bind capture worker lifetime to control service")
    spec = read_json(args.spec)
    capture = None

    def reply(value):
        print(json.dumps(value, allow_nan=False), flush=True)

    try:
        verify_capture_runtime(spec)
        backend = spec["recipe"].get("capture_backend", "portable")
        from local_platform.native.allocated_resources import configure_worker
        renderer = ("egl" if backend == "portable" else "sapien") if spec["recipe"]["resource_mode"] == "gpu" else None
        configure_worker(renderer)
        spec["output_dir"] = str(Path(args.output_dir).resolve())
        from .capture_identity import load_backend
        capture = load_backend(backend)(spec)
        reply({"ok": True, **capture.view()})
        while True:
            if not select.select([sys.stdin], [], [], 10)[0]:
                reply({"ok": False, "terminal": True, "reason": "device_disconnected"})
                break
            line = sys.stdin.readline(4097)
            if not line:
                break
            if len(line) > 4096:
                raise ValueError("Oversized capture input")
            try:
                message = json.loads(line)
                operation = message.get("operation")
                if operation == "step":
                    result = capture.step(message["input"])
                elif operation == "heartbeat":
                    capture._budget()
                    result = capture.view()
                elif operation == "finish":
                    result = capture.finish(args.output_dir)
                else:
                    raise ValueError("Unknown capture operation")
            except CaptureLimit as exc:
                reply({"ok": False, "terminal": True, "reason": str(exc)})
                break
            except (ValueError, KeyError) as exc:
                reply({"ok": False, "reason": str(exc)})
                continue
            # A successful operation may already have advanced physics. JSON
            # encoding/transport failure is terminal, never an input rejection.
            reply({"ok": True, **result})
            if operation == "finish":
                break
    except Exception as exc:
        reply({"ok": False, "terminal": True, "reason": str(exc)[:1000]})
    finally:
        if capture is not None:
            capture.close()


if __name__ == "__main__":
    main()
