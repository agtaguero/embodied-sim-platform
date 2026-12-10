"""Read back a completed LIBERO or RoboCasa sequence and all its recordings."""
from datetime import datetime, timezone
from pathlib import Path

from local_platform.robodojo.contracts import read_json, verify_seal
from scripts.validation.readback_robodojo_invocation import decode_video, file_hash, run_readback_cli
from scripts.validation.readback_robodojo_invocation import readback_resources as readback_resources


def recollect(directory, benchmark):
    """Reuse each benchmark's collector against its original on-disk request."""
    if benchmark == "libero":
        from local_platform.libero_execution.results import collect

        spec = {"cwd": str(directory), "configuration": read_json(directory / "native-config.json"),
                "policy_identity": file_hash(directory / "policy-config.json")}
    elif benchmark == "robocasa":
        from local_platform.robocasa_serial.results import collect

        request = directory / "request.json"
        spec = {**read_json(request), "cwd": str(directory), "request_sha256": file_hash(request)}
    else:
        raise ValueError("Only LIBERO and RoboCasa continuous native sequences are supported")
    return collect(spec, exit_code=0)


def audit(result_path, *, execution_id, expected_cases, ffmpeg):
    result_path = result_path.resolve(strict=True)
    result = read_json(result_path)
    verify_seal(result, "Completed native sequence")
    if (result["execution_id"] != execution_id or result["status"] != "completed"
            or not result["cleanup_complete"] or result["native_returncode"] != 0
            or result["execution_errors"] != 0):
        raise ValueError("Sequence has not completed cleanly for the expected execution")
    cases = result["cases"]
    if (expected_cases < 1 or result["requested_cases"] != expected_cases
            or result["completed_cases"] != expected_cases or len(cases) != expected_cases):
        raise ValueError("Sequence does not cover its expected case budget")
    if len({case["case_id"] for case in cases}) != expected_cases:
        raise ValueError("Repeated case identity")
    collected = recollect(result_path.parent, result["benchmark_id"])
    for field, value in collected.items():
        actual = ([{k: v for k, v in case.items() if k != "case_id"} for case in cases]
                  if field == "cases" else result[field])
        if actual != value:
            raise ValueError(f"Sealed result differs from original native evidence: {field}")
    report = {"observed_at": datetime.now(timezone.utc).isoformat(),
              "benchmark": result["benchmark_id"], "execution_id": execution_id,
              "run_id": result["run_id"], "result_sha256": file_hash(result_path),
              "result_seal": result["sha256"], "cases": expected_cases,
              "metrics": result["metrics"], "videos": [], "official_score_comparable": False}
    seen = set()
    for case in cases:
        video = case["video"]
        if video is None or video["path"] in seen:
            raise ValueError("Case recording is missing or reused")
        seen.add(video["path"])
        decoded = decode_video(Path(video["path"]), ffmpeg)
        if result["benchmark_id"] == "libero":
            media = read_json(Path(case["media"]["manifest"]["path"]))
            clip = media["clips"][0]
            if (media["status"] != "complete" or media["partial"]
                    or decoded["frames"] != clip["frames"] or decoded["frames"] != media["frame_count"]
                    or decoded["frames"] != case["steps"] + 1
                    or decoded["dimensions"] != [clip["width"], clip["height"]]):
                raise ValueError("LIBERO recording differs from its step count or media manifest")
        report["videos"].append({"case_id": case["case_id"], "task_id": case["task_id"],
                                 "episode_index": case["episode_index"], **video, **decoded})
    report.update(status="passed_native_results_and_media_readback", execution_errors=0,
                  cleanup_complete=True, native_qualification_flags_unchanged=True,
                  decoded_frames=sum(v["frames"] for v in report["videos"]))
    return report


def main(argv=None):
    run_readback_cli(audit, __doc__, argv)


if __name__ == "__main__":
    main()
