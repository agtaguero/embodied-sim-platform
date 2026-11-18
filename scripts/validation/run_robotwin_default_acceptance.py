"""Run the frozen 50-task RoboTwin default on the local execution queue."""
import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.protocol_plans import ProtocolPlanService
from local_platform.robotwin_execution.model_registry import RoboTwinModelRegistry
from local_platform.robotwin_serial.service import PROTOCOL_ID, RoboTwinSerialService
from local_platform.evaluation_protocols import get_protocol
from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle
from local_platform.runs.manager import Manager
from scripts.validation.readback_robodojo_invocation import decode_video, readback_resources


def run(output, settings):
    output.mkdir(parents=True, exist_ok=False)
    manager = Manager(output / "data")
    registry = RoboTwinModelRegistry(manager, **settings["robotwin_execution"])
    plans = ProtocolPlanService(manager.directory)
    native = RoboTwinSerialService(manager, plans, registry)
    _, plans, services = bind_evaluation_lifecycle(manager, plans, robotwin_serial_execution=native)
    service = services["robotwin_serial_execution"]
    manager.register_run_handler("robotwin_serial_native", service)
    manager.start()
    try:
        model = registry.submit()
        registry.execute(model["id"])
        model = registry.model(model["id"], require_ready=True)
        print("Qualified", model["id"], flush=True)
        plan = plans.create({"name": "RoboTwin 50 × 2 × 100", "selection": {
            "protocol_id": PROTOCOL_ID, "expected_sha256": get_protocol(PROTOCOL_ID)["sha256"]}})
        execution = service.create({"plan_id": plan["id"], "model_id": model["id"]})
        identifier = execution["id"]
        print("Execution", identifier, flush=True)
        service.enqueue_pending(identifier, {})
        try:
            while True:
                detail = service.get(identifier)
                for stream in detail["streams"]:
                    if stream["status"] in {"failed", "cancelled"}:
                        raise RuntimeError(f"{stream['configuration_id']}: {stream['error']}")
                if detail["results_complete"]:
                    break
                time.sleep(30)
        except BaseException:
            service.cancel(identifier)
            raise
        assert detail["default_score_complete"] and detail["requested_cases"] == 10000
        frames = videos = 0
        with readback_resources(output / "media-audit") as lease:
            for stream in detail["streams"]:
                result = service.attempt(identifier, stream["stream_id"], stream["run_id"])["result"]
                for case in result["cases"]:
                    decoded = decode_video(Path(case["video"]["path"]), ROOT / ".runtimes/tools/bin/ffmpeg")
                    assert decoded["dimensions"] == [320, 240]
                    frames += decoded["frames"]
                    videos += 1
            lease.assert_current()
        assert videos == 10000
        (output / "result.json").write_text(json.dumps({"execution_id": identifier, "model_id": model["id"],
            "metrics": detail["metrics"], "decoded_videos": videos, "decoded_frames": frames}, indent=2))
    finally:
        manager.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--settings", required=True, type=Path)
    args = parser.parse_args()
    run(args.output.resolve(), json.loads(args.settings.read_text()))
