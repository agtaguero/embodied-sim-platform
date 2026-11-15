"""Checks added by offline readback beyond the existing native collectors."""
import copy
import json
import subprocess

import pytest

from local_platform.robodojo.contracts import sealed
from scripts.validation import readback_native_sequence as reader


@pytest.fixture
def invocation(tmp_path, monkeypatch):
    media = tmp_path / "media.json"
    media.write_text(json.dumps({"status": "complete", "partial": False, "frame_count": 3,
                                 "clips": [{"frames": 3, "width": 128, "height": 128}]}))
    result = {"execution_id": "execution", "run_id": "run", "benchmark_id": "libero",
              "status": "completed", "cleanup_complete": True, "native_returncode": 0,
              "execution_errors": 0, "requested_cases": 1, "completed_cases": 1,
              "metrics": {"success": 0}, "cases": [{"case_id": "case", "task_id": "task",
                  "episode_index": 0, "steps": 2, "success": False,
                  "video": {"path": str(tmp_path / "video.mp4")},
                  "media": {"manifest": {"path": str(media)}}}]}
    collected = copy.deepcopy({k: result[k] for k in ("cases", "metrics")})
    del collected["cases"][0]["case_id"]
    monkeypatch.setattr(reader, "recollect", lambda directory, benchmark: collected)
    monkeypatch.setattr(reader, "decode_video", lambda path, ffmpeg: {"frames": 3, "dimensions": [128, 128]})
    return tmp_path / "platform-result.json", result


def audit(invocation, expected_cases=1):
    path, result = invocation
    path.write_text(json.dumps(sealed(result)))
    return reader.audit(path, execution_id="execution", expected_cases=expected_cases, ffmpeg="unused")


def test_complete_readback_preserves_unqualified_status(invocation):
    result = audit(invocation)
    assert result["decoded_frames"] == 3 and result["cases"] == 1
    assert not result["official_score_comparable"] and result["native_qualification_flags_unchanged"]


def test_partial_budget_cannot_pass(invocation):
    with pytest.raises(ValueError, match="budget"):
        audit(invocation, expected_cases=2)


def test_recollected_evidence_must_match_sealed_result(invocation):
    invocation[1]["metrics"] = {"success": 1}
    with pytest.raises(ValueError, match="original native evidence: metrics"):
        audit(invocation)


def test_decoded_frames_must_match_native_steps(invocation, monkeypatch):
    monkeypatch.setattr(reader, "decode_video", lambda path, ffmpeg: {"frames": 4, "dimensions": [128, 128]})
    with pytest.raises(ValueError, match="recording differs"):
        audit(invocation)


def test_decoder_failure_is_not_reported_as_pass(invocation, monkeypatch):
    def fail(path, ffmpeg):
        raise subprocess.CalledProcessError(1, "ffmpeg")

    monkeypatch.setattr(reader, "decode_video", fail)
    with pytest.raises(subprocess.CalledProcessError):
        audit(invocation)
