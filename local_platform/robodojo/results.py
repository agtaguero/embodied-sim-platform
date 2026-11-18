"""Read native outcomes without turning execution errors into task failures."""
import math
import hashlib
from pathlib import Path
import stat

from .contracts import integer, read_json, verify_seal

CAMERAS = ("cam_head", "cam_left_wrist", "cam_right_wrist")
EXCEPTION_MARKER = "[Eval] unhandled exception during reset/run_eval:"


def execution_errors(log_path):
    """Count native exceptions, including Kit shutdowns that return exit code 0.

    The evaluator prints a marker followed by a traceback for caught episode
    exceptions. Count that pair once; startup exceptions only have a traceback.
    Chained Python tracebacks also describe one failure, not multiple episodes.
    """
    count, examples = 0, []
    covered = False
    in_traceback = False
    example_index = None
    pending_traceback = False
    with Path(log_path).open(errors="replace") as stream:
        for line in stream:
            if EXCEPTION_MARKER in line:
                example = line.split(EXCEPTION_MARKER, 1)[1].strip()[:1000]
                # Gym logs an exception before re-raising it. The enclosing
                # native evaluator then emits its marker and traceback again.
                if pending_traceback:
                    if example_index is not None:
                        examples[example_index] = example
                else:
                    count += 1
                    if len(examples) < 16:
                        examples.append(example)
                covered = True
                in_traceback = False
                example_index = None
                pending_traceback = False
            elif line.startswith("Traceback (most recent call last):"):
                if not covered:
                    count += 1
                    pending_traceback = True
                    example_index = len(examples) if len(examples) < 16 else None
                    if example_index is not None:
                        examples.append("Native Python traceback (no terminal exception line)")
                covered = False
                in_traceback = True
            elif line.startswith(("During handling of the above exception,", "The above exception was the direct cause")):
                covered = True
            elif in_traceback:
                if line.strip() and not line[0].isspace():
                    if example_index is not None:
                        examples[example_index] = line.strip()[:1000]
                    in_traceback = False
            elif line.strip():
                covered = False
                pending_traceback = False
    return {"count": count, "examples": examples}


def _number(value, label, maximum):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= maximum:
        raise ValueError(f"Invalid native {label}")
    return value


def collect(spec, inventory, *, returncode, errors):
    """Collect only after the evaluator exits; partial results remain partial.

    The caller verifies the frozen inventory against assets before execution.
    Here its seal binds native layout indices to the same candidate ordering.
    Video entries identify files, not a claim that decoding has been validated.
    """
    verify_seal(inventory, "Layout inventory")
    if (inventory["provenance"] != "verified_remote_inventory"
            or inventory["configuration_id"] != spec["configuration_id"]
            or inventory["eval_seed"] != spec["eval_seed"]):
        raise ValueError("Result layout identity differs from the invocation")
    if type(returncode) is not int:
        raise ValueError("Collect results only after the native process exits")
    integer(errors["count"], "execution error count")
    directory = Path(spec["result_directory"])
    if not directory.resolve().is_relative_to(Path(spec["cwd"]).resolve()):
        raise ValueError("Native results escape the invocation workspace")
    result_path = directory / "_result.json"
    cases, native = [], None
    if result_path.exists():
        native = read_json(result_path)
        count = integer(native["eval_time"], "native evaluated count", 0, spec["requested_cases"])
        details = native["details"]
        if not isinstance(details, dict) or set(details) != {str(i) for i in range(count)}:
            raise ValueError("Native result count and episode indices disagree")
        seen = set()
        for index in range(count):
            detail = details[str(index)]
            layout_id = integer(detail["layout_id"], "layout index", 0, len(inventory["candidates"]) - 1)
            layout = inventory["candidates"][layout_id]
            if layout_id in seen or layout["layout_id"] != layout_id:
                raise ValueError("Native result repeats or misidentifies a layout")
            seen.add(layout_id)
            success = detail["success"]
            score = _number(detail["score"], "case score", 1)
            if type(success) is not bool or (success and score != 1):
                raise ValueError("Invalid native success or success score")
            videos, missing = {}, []
            for camera in CAMERAS:
                path = directory / f"episode_{index:07d}_{camera}_{'success' if success else 'fail'}.mp4"
                if not path.exists():
                    missing.append(camera)
                    continue
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
                    raise ValueError("Native video must be a nonempty regular file")
                content = hashlib.sha256()
                with path.open("rb") as video:
                    for block in iter(lambda: video.read(1024**2), b""):
                        content.update(block)
                after = path.lstat()
                if any(getattr(info, key) != getattr(after, key) for key in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")):
                    raise ValueError("Native video changed during result collection")
                videos[camera] = {"path": str(path), "size_bytes": info.st_size, "sha256": content.hexdigest()}
            cases.append({"episode_index": index, "layout_id": layout_id,
                          "layout_path": layout["relative_path"], "layout_sha256": layout["sha256"],
                          "success": success, "score": score, "videos": videos, "missing_cameras": missing})
        success_rate = sum(row["success"] for row in cases) / count if count else 0
        score = sum(row["score"] for row in cases) / count * 100 if count else 0
        for field, expected, maximum in (("success_rate", success_rate, 1), ("score", score, 100)):
            if not math.isclose(_number(native[field], field, maximum), expected, rel_tol=1e-8, abs_tol=1e-8):
                raise ValueError(f"Native {field} differs from its case outcomes")
    manifest = directory.parent / f"_resume_{spec['run_id']}.json"
    unstable = None
    if manifest.is_file():
        snapshot = read_json(manifest)
        if (snapshot["run_id"] != spec["run_id"] or snapshot["task_name"] != spec["configuration_id"]
                or snapshot["eval_seed"] != spec["eval_seed"]):
            raise ValueError("Native resume manifest belongs to another invocation")
        unstable = integer(snapshot["unstable_nums"], "native unstable count")
    complete = len(cases) == spec["requested_cases"]
    if returncode != 0 or errors["count"]:
        status = "execution_failed"
    else:
        status = "completed" if complete else "incomplete"
    return {"schema_version": "robodojo-native-result.v1", "status": status,
            "run_id": spec["run_id"], "configuration_id": spec["configuration_id"], "eval_seed": spec["eval_seed"],
            "budget_kind": spec["budget_kind"], "requested_cases": spec["requested_cases"],
            "evaluated_cases": len(cases), "successes": sum(row["success"] for row in cases),
            "task_failures": sum(not row["success"] for row in cases), "execution_errors": errors,
            "returncode": returncode, "native_unstable_count": unstable, "native_result": native, "cases": cases,
            "layout_inventory_sha256": inventory["sha256"],
            "video_files_complete": complete and all(not row["missing_cameras"] for row in cases),
            "video_decode_validated": False, "official_score_available": False}
