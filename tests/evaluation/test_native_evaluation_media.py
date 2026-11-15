"""Actual CPU encoders and synthetic native observations, never GPU admission."""
import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np
import pytest

from local_platform.native import episode_media as evaluation_media


@pytest.fixture
def ffmpeg(monkeypatch):
    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    executable = imageio_ffmpeg.get_ffmpeg_exe()
    monkeypatch.setenv("SIM_PLATFORM_FFMPEG", executable)
    return executable


def manifest_of(recorded):
    ref = recorded["manifest"]
    path = Path(ref["path"])
    assert path.stat().st_size == ref["size_bytes"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == ref["sha256"]
    value = json.loads(path.read_text())
    for artifact in [*value["clips"], *([value["latest_frame"]] if value.get("latest_frame") else [])]:
        file = path.parent / artifact["file"]
        assert file.stat().st_size == artifact["size_bytes"]
        assert hashlib.sha256(file.read_bytes()).hexdigest() == artifact["sha256"]
    return value


def test_partial_video_uses_real_simulation_time_and_decodes(tmp_path, ffmpeg):
    media = evaluation_media.EpisodeMedia(tmp_path, enabled=True, camera="camera", outer_run_id="outer",
                                          width=32, height=24, simulation_origin=125.)
    for step, elapsed in enumerate([0., .2, .4]):
        media.capture(np.full((24, 32, 3), step * 60, np.uint8), step=step,
                      simulation_time=125. + elapsed)
    value = manifest_of(media.finish(complete=False))
    assert value["status"] == "interrupted" and value["partial"]
    assert value["outer_run_id"] == "outer" and value["simulation_origin"] == 125.
    assert value["clips"][0]["frames"] == 5
    assert value["clips"][0]["duration_seconds"] == .5
    assert value["clips"][0]["simulation_duration_seconds"] == pytest.approx(.4)
    subprocess.run([ffmpeg, "-v", "error", "-i", str(tmp_path / "episode-0001.mp4"),
                    "-f", "null", "-"], check=True, capture_output=True, timeout=10)


def test_video_budget_finalizes_partial_without_fabricating_new_frames(tmp_path, ffmpeg, monkeypatch):
    monkeypatch.setattr(evaluation_media, "MAX_MEDIA_FRAMES", 3)
    media = evaluation_media.EpisodeMedia(tmp_path, enabled=True, camera="camera", outer_run_id="outer",
                                          width=32, height=24, simulation_origin=0.)
    media.capture(np.zeros((24, 32, 3), np.uint8), step=0, simulation_time=0.)
    media.capture(np.ones((24, 32, 3), np.uint8), step=100, simulation_time=10.)
    value = manifest_of(media.finish(complete=True))
    assert value["status"] == "interrupted" and value["partial"]
    assert value["clips"][0]["frames"] == 1
    assert value["latest_frame"]["step"] == 0
    assert "budget" in value["error"]
