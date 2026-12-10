"""Audit a completed native invocation without changing its sealed qualification."""
import argparse
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from local_platform.robodojo.contracts import read_json, verify_seal
from local_platform.robodojo.results import CAMERAS
from local_platform.native.processes import OwnedProcesses
from scripts.validation.resource_pool import diagnostic_lease

_READBACK_RESOURCES = ContextVar('native_readback_resources', default=None)
ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def readback_resources(directory, *, cpu_threads=None):
    """All decoders borrow the audit's CPU lease through report publication."""
    directory = Path(directory).resolve()
    with diagnostic_lease(directory/'capacity', 'native_media_readback', mode='cpu_shared',
                          cpu_threads=cpu_threads) as lease:
        token = _READBACK_RESOURCES.set((lease,directory))
        try:
            yield lease
        finally:
            _READBACK_RESOURCES.reset(token)


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            digest.update(block)
    return digest.hexdigest()


def decode_video(path, ffmpeg):
    resources = _READBACK_RESOURCES.get()
    if resources is None:
        raise RuntimeError('Video readback requires a CPU resource lease')
    lease,directory = resources
    lease.assert_current()
    threads = str(lease.cpu_slots)
    command = ["nice", "-n", "15", str(ffmpeg), "-v", "info", "-nostats", "-xerror",
               "-threads", threads, "-filter_threads", threads, "-filter_complex_threads", threads,
               "-i", str(path), "-progress", "pipe:1", "-threads", threads, "-f", "null", "-"]
    registry = directory/('decode-'+uuid.uuid4().hex+'.json')
    environment = lease.child_environment({**os.environ,'PYTHONPATH':str(ROOT)+os.pathsep+os.environ.get('PYTHONPATH','')})
    with OwnedProcesses(registry) as owner, tempfile.TemporaryFile() as log:
        process = owner.start(command,cwd=Path.cwd(),env=environment,stdout=log,
                              pass_fds=lease.pass_fds)
        code = process.wait(timeout=120)
        log.seek(0)
        output = log.read().decode('utf-8',errors='replace')
        if code:
            raise subprocess.CalledProcessError(code,command,output=output)
    lease.assert_current()
    progress = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    header = next(line for line in output.splitlines() if "Stream #" in line and "Video:" in line)
    dimensions = re.search(r"\b(\d{2,5})x(\d{2,5})\b", header)
    if progress.get("progress") != "end" or int(progress["frame"]) < 1 or dimensions is None:
        raise ValueError(f"Incomplete video decode: {path}")
    return {"frames": int(progress["frame"]), "dimensions": list(map(int, dimensions.groups()))}


def audit(result_path, *, execution_id, expected_cases, ffmpeg):
    result_path = result_path.resolve(strict=True)
    result = read_json(result_path)
    verify_seal(result, "Completed RoboDojo result")
    if (result["execution_id"] != execution_id or result["status"] != "completed"
            or not result["cleanup_complete"] or result["returncode"] != 0
            or result["execution_errors"]["count"] != 0):
        raise ValueError("Invocation has not completed cleanly for the expected execution")
    cases, native = result["cases"], result["native_result"]
    if (expected_cases < 1 or result["requested_cases"] != expected_cases
            or result["evaluated_cases"] != expected_cases or len(cases) != expected_cases
            or native["eval_time"] != expected_cases
            or set(native["details"]) != {str(i) for i in range(expected_cases)}):
        raise ValueError("Invocation does not cover its expected case budget")
    if len({c["case_id"] for c in cases}) != expected_cases:
        raise ValueError("Repeated case identity")
    report = {"observed_at": datetime.now(timezone.utc).isoformat(),
              "run_id": result["run_id"], "execution_id": execution_id,
              "result_sha256": file_hash(result_path), "result_seal": result["sha256"],
              "cases": expected_cases, "videos": [], "official_score_comparable": False,
              "policy_returncode": result["policy_returncode"], "cleanup_complete": True}
    directories, paths = set(), set()
    for index, case in enumerate(cases):
        if (case["episode_index"] != index or case["missing_cameras"]
                or set(case["videos"]) != set(CAMERAS)
                or native["details"][str(index)] != {k: case[k] for k in ("layout_id", "score", "success")}):
            raise ValueError("Native episode, camera coverage or outcome differs")
        frames = set()
        for camera, artifact in case["videos"].items():
            path = Path(artifact["path"])
            suffix = "success" if case["success"] else "fail"
            if (path.resolve(strict=True) != path or not path.is_relative_to(result_path.parent)
                    or path.name != f"episode_{index:07d}_{camera}_{suffix}.mp4" or path in paths):
                raise ValueError("Video path does not identify this native case and camera")
            if path.stat().st_size != artifact["size_bytes"] or file_hash(path) != artifact["sha256"]:
                raise ValueError(f"Video bytes differ from the sealed result: {path}")
            decoded = decode_video(path, ffmpeg)
            frames.add(decoded["frames"])
            directories.add(path.parent)
            paths.add(path)
            report["videos"].append({"case_id": case["case_id"], "camera": camera,
                                     **artifact, **decoded})
        if len(frames) != 1:
            raise ValueError("Native camera frame counts differ within an episode")
    if len(directories) != 1:
        raise ValueError("Invocation videos have different native result directories")
    native_path = directories.pop() / "_result.json"
    if read_json(native_path) != native:
        raise ValueError("Native result file differs from the sealed platform copy")
    successes = sum(case["success"] for case in cases)
    if (result["successes"] != successes or result["task_failures"] != expected_cases - successes
            or not math.isclose(native["success_rate"], successes / expected_cases, abs_tol=1e-8)
            or not math.isclose(native["score"], sum(c["score"] for c in cases) / expected_cases * 100, abs_tol=1e-8)):
        raise ValueError("Native aggregate does not match the episode outcomes")
    report.update(status="passed_native_results_and_media_readback", successes=successes,
                  native_result_sha256=file_hash(native_path), execution_errors=0,
                  decoded_frames=sum(v["frames"] for v in report["videos"]))
    return report


def run_readback_cli(audit, description, argv):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--execution-id", required=True)
    parser.add_argument("--expected-cases", type=int, required=True)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cpu-threads",type=int,help="Optional per-audit CPU budget; default follows the pool")
    args = parser.parse_args(argv)
    if args.output.exists():
        raise FileExistsError(args.output)
    with readback_resources(args.output.with_suffix('.resources'),cpu_threads=args.cpu_threads) as lease:
        report = audit(args.result, execution_id=args.execution_id,
                       expected_cases=args.expected_cases, ffmpeg=args.ffmpeg)
        lease.assert_current()
        with args.output.open("x") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")
    print(json.dumps({k: v for k, v in report.items() if k != "videos"}))


def main(argv=None):
    run_readback_cli(audit, __doc__, argv)


if __name__ == "__main__":
    main()
