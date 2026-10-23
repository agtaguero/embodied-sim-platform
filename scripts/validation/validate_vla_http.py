#!/usr/bin/env python3
"""Run real pretrained registration + one shared LIBERO case through the local API.

Can wait for independently running installers. It never installs a model, reads
credentials, registers test weights, or retries a failed GPU validation silently.
Every requested model must finish a native case; task failure is an honest score.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

ROOT = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / ".sim-platform-root").is_file()
    or ((parent / "local_platform").is_dir() and (parent / "scripts").is_dir())
)
sys.path.insert(0, str(ROOT))
from local_platform.vla.catalog import MODELS
from local_platform.runners.libero import TASK_IDS


class APIError(RuntimeError):
    def __init__(self, code, detail):
        self.code, self.detail = code, detail
        super().__init__(f"HTTP {code}: {detail}")


def verify_actions(url, run_id, result, destination):
    import math
    trace = result["provenance"]["action_trace"]
    if trace["file"] != "policy-actions.jsonl" or trace["schema"] != "libero-executed-actions.v1":
        raise ValueError("Unexpected executed action trace artifact")
    with urllib.request.urlopen(f"{url}/api/runs/{run_id}/artifacts/{trace['file']}", timeout=30) as response:
        content = response.read(16 * 1024**2 + 1)
    if (len(content) > 16 * 1024**2 or len(content) != trace["size_bytes"]
            or hashlib.sha256(content).hexdigest() != trace["sha256"]):
        raise ValueError("Executed action trace does not match the frozen run report")
    entries = [json.loads(line) for line in content.splitlines()]
    if len(entries) != trace["rows"] or len(entries) != sum(e["steps"] for e in result["episodes"]):
        raise ValueError("Executed action trace coverage differs from the native step count")
    cursor = 0
    for episode in result["episodes"]:
        for step in range(1, episode["steps"] + 1):
            entry = entries[cursor]
            cursor += 1
            if (entry["case_id"] != episode["case_id"] or entry["episode"] != episode["episode"]
                    or entry["step"] != step or entry["inference_seq"] != step
                    or not math.isclose(entry["simulation_time_seconds"], step / 20, abs_tol=1e-6)):
                raise ValueError("Executed action trace case or native time is inconsistent")
            if len(entry["action"]) != 7 or any(type(a) not in (int, float) or not math.isfinite(a) or abs(a) > 1 for a in entry["action"]):
                raise ValueError("Executed action trace contains an invalid command")
    path = destination / trace["file"]
    path.write_bytes(content)
    return {"file": str(path), "sha256": trace["sha256"], "executed_actions": len(entries),
            "all_native_steps_covered": True, "excludes_warmup": True}


def verify_video(url, run_id, manifest, destination):
    import imageio_ffmpeg
    import numpy as np
    if manifest.get("status") != "complete" or len(manifest.get("clips", [])) != 1:
        raise RuntimeError("Native evaluation did not finalize exactly one complete episode video")
    clip = manifest["clips"][0]
    if Path(clip["file"]).name != clip["file"] or not clip["file"].endswith(".mp4"):
        raise ValueError("Unexpected video artifact filename")
    video_url = f"{url}/api/runs/{run_id}/artifacts/{clip['file']}"
    destination.mkdir()
    video = destination / clip["file"]
    total = 0
    with urllib.request.urlopen(video_url, timeout=30) as response, video.open("wb") as stream:
        while data := response.read(1024 * 1024):
            total += len(data)
            if total > 256 * 1024**2:
                raise ValueError("Recorded video exceeds the platform's bounded media budget")
            stream.write(data)
    with video.open("rb") as stream:
        prefix = stream.read(128)
    with urllib.request.urlopen(urllib.request.Request(video_url, headers={"Range": "bytes=0-127"}), timeout=30) as response:
        if response.status != 206 or response.read() != prefix:
            raise RuntimeError("Browser range seeking is not supported correctly")
    frames = imageio_ffmpeg.read_frames(str(video), pix_fmt="rgb24")
    metadata = next(frames)
    count, first, last = 0, None, None
    for frame in frames:
        last = np.frombuffer(frame, dtype=np.uint8)
        if first is None:
            first = last
        count += 1
    if count != clip["frames"] or metadata["size"] != (640, 480) or first is None or first.std() < 3:
        raise RuntimeError("Recorded video is blank, incorrectly sized or incompletely decoded")
    return {"file": str(video), "bytes": total, "decoded_frames": count, "range_seek_verified": True,
            "first_last_mean_pixel_difference": float(np.abs(first.astype(float) - last.astype(float)).mean())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="append", choices=tuple(MODELS), required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--task-index", type=int, choices=range(10), default=0)
    parser.add_argument("--init-state-index", type=int, choices=range(50), default=0)
    parser.add_argument("--wait-install-seconds", type=int, default=0)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.url.rstrip("/") != "http://127.0.0.1:8080":
        parser.error("This validation release targets only the local loopback workbench")
    if not 0 <= args.wait_install_seconds <= 24 * 3600:
        parser.error("Installation wait budget must be 0..86400 seconds")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    pending = list(dict.fromkeys(args.model))
    install_deadline = time.monotonic() + args.wait_install_seconds
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "purpose": "actual_public_vla_native_case_validation",
              "task_id": TASK_IDS[args.task_index], "init_state_index": args.init_state_index,
              "status": "running", "models": {}, "not_a_full_suite_score": True}

    def save():
        temporary = args.output_dir / "report.tmp"
        temporary.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
        temporary.replace(args.output_dir / "report.json")

    def request(path, payload=None, *, key=None):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        req = urllib.request.Request(args.url + "/api" + path,
            data=None if payload is None else json.dumps(payload).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            data = exc.read(8192).decode(errors="replace")
            raise APIError(exc.code, data) from exc

    def wait_status(path, active, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = request(path)
            if value["status"] not in active:
                return value
            time.sleep(3)
        raise TimeoutError(f"Validation exceeded wall budget: {path}")

    save()
    try:
        while pending:
            catalog = {row["key"]: row for row in request("/models/pretrained")["items"]}
            progressed = False
            for key in list(pending):
                row = catalog[key]
                report["models"].setdefault(key, {})["installation_status"] = row["status"]
                save()
                if row["status"] == "NOT_INSTALLED":
                    continue
                if row["status"] in {"READY", "VALIDATING"}:
                    model = request("/models/" + row["model_id"])
                else:
                    try:
                        model = request(f"/models/pretrained/{key}/validate", {})
                    except APIError as exc:
                        if exc.code == 409 and time.monotonic() < install_deadline:
                            # Checkpoint files can finish before the independent runtime installer.
                            report["models"][key]["installation_detail"] = exc.detail
                            save()
                            continue
                        raise
                print(f"{key}: validating actual checkpoint {model['id']}", flush=True)
                report["models"][key].update(model_id=model["id"], status=model["status"])
                save()
                if model["status"] == "VALIDATING":
                    model = wait_status("/models/" + model["id"], {"VALIDATING"}, 3600)
                if model["status"] != "READY":
                    raise RuntimeError(f"{key}: real checkpoint validation rejected: {model.get('error')}")
                run = request("/evaluations", {"model_id": model["id"], "task_id": report["task_id"],
                    "init_state_index": args.init_state_index, "episodes": 1, "capture_mode": "video"},
                    key="vla-native-" + hashlib.sha256((str(args.output_dir.resolve()) + key).encode()).hexdigest()[:32])
                report["models"][key].update(status="evaluating", run_id=run["id"], validation=model["validation"])
                save()
                print(f"{key}: native LIBERO video run {run['id']}", flush=True)
                run = wait_status("/runs/" + run["id"], {"queued", "running"}, 10800)
                if run["status"] != "succeeded":
                    raise RuntimeError(f"{key}: native run failed: {run.get('error')}")
                result = request("/runs/" + run["id"] + "/artifacts/result.json")
                if result["episodes"][0]["outcome"] == "POLICY_ERROR":
                    raise RuntimeError(f"{key}: checkpoint loaded but policy failed inside its native case")
                media = request("/runs/" + run["id"] + "/media")
                video_check = verify_video(args.url, run["id"], media, args.output_dir / key)
                action_check = verify_actions(args.url, run["id"], result, args.output_dir / key)
                report["models"][key].update(status="complete", result=result, media=media,
                    video_validation=video_check, action_trace_validation=action_check)
                save()
                pending.remove(key)
                progressed = True
                print(f"{key}: complete, native outcome={result['episodes'][0]['outcome']}", flush=True)
            if pending:
                if time.monotonic() >= install_deadline:
                    raise TimeoutError("Installations are not ready within wait budget: " + ", ".join(pending))
                if not progressed:
                    time.sleep(15)
        report["status"] = "complete"
        save()
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        report.update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed", error=str(exc))
        save()
        raise


if __name__ == "__main__":
    raise SystemExit(main())
