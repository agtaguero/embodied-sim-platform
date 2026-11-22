"""Supervised launcher for saved-state physics and optional CPU rendering."""
import argparse
from pathlib import Path

from . import worker


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args(argv)
    try:
        worker._configure_service_limits()
        request = worker._read_request(args.request)
        if isinstance(request, dict) and request.get("render") is True:
            # Device ordinals belong to the child's EGL namespace. Select the
            # renderer before MuJoCo opens a display or restores the physics.
            from local_platform.generation.software_egl import configure_device
            configure_device()
        result = worker.execute(request)
    except Exception as exc:
        worker._write_result(args.result, {"status": "failed", "error": {"type": type(exc).__name__, "message": str(exc)[:2000]}})
        return 1
    worker._write_result(args.result, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
