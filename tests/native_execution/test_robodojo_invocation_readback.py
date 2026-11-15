"""Independent audit rejects incomplete, mismatched and corrupt native evidence."""
import hashlib
import json

import pytest

from local_platform.robodojo.contracts import sealed
from scripts.validation import readback_robodojo_invocation as reader


@pytest.fixture
def invocation(tmp_path, monkeypatch):
    cases = []
    for index, success in enumerate((True, False)):
        videos = {}
        for camera in reader.CAMERAS:
            path = tmp_path / f"episode_{index:07d}_{camera}_{'success' if success else 'fail'}.mp4"
            path.write_bytes(b"video fixture")
            videos[camera] = {"path": str(path), "size_bytes": path.stat().st_size,
                              "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        cases.append({"case_id": f"case-{index}", "episode_index": index, "layout_id": index,
                      "score": 1 if success else .25, "success": success,
                      "missing_cameras": [], "videos": videos})
    native = {"eval_time": 2, "success_rate": .5, "score": 62.5,
              "details": {str(i): {k: c[k] for k in ("layout_id", "score", "success")}
                          for i, c in enumerate(cases)}}
    (tmp_path / "_result.json").write_text(json.dumps(native))
    result = {"execution_id": "execution", "run_id": "run", "status": "completed",
              "cleanup_complete": True, "returncode": 0, "policy_returncode": -15,
              "execution_errors": {"count": 0}, "requested_cases": 2, "evaluated_cases": 2,
              "cases": cases, "native_result": native, "successes": 1, "task_failures": 1}
    monkeypatch.setattr(reader, "decode_video", lambda path, ffmpeg: {"frames": 10, "dimensions": [640, 480]})
    return tmp_path / "platform-result.json", result


def audit(invocation):
    path, result = invocation
    path.write_text(json.dumps(sealed(result)))
    return reader.audit(path, execution_id="execution", expected_cases=2, ffmpeg="unused")


def test_readback_preserves_task_failures_and_owner_terminated_policy(invocation):
    report = audit(invocation)
    assert report["successes"] == 1 and report["cases"] == 2
    assert report["policy_returncode"] == -15 and not report["official_score_comparable"]
    assert len(report["videos"]) == 6 and report["decoded_frames"] == 60


@pytest.mark.parametrize("change", ["partial", "exception", "case", "native", "video", "frames"])
def test_readback_rejects_incomplete_or_mismatched_evidence(invocation, monkeypatch, change):
    path, result = invocation
    if change == "partial":
        result["evaluated_cases"] = 1
    elif change == "exception":
        result["execution_errors"]["count"] = 1
    elif change == "case":
        result["cases"][1]["case_id"] = result["cases"][0]["case_id"]
    elif change == "native":
        (path.parent / "_result.json").write_text("{}")
    elif change == "video":
        next(path.parent.glob("*.mp4")).write_bytes(b"corrupt")
    else:
        monkeypatch.setattr(reader, "decode_video", lambda p, _: {
            "frames": 11 if "cam_head" in p.name else 10, "dimensions": [640, 480]})
    with pytest.raises(ValueError):
        audit(invocation)
