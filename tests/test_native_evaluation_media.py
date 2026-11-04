"""Actual CPU encoders and synthetic native observations, never GPU admission."""
import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np
import pytest

from local_platform import native_episode_media as evaluation_media
from local_platform.robotwin_execution import runner as robotwin_runner
from local_platform.robotwin_execution.ledger import RoboTwinAdmissionLedger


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


@pytest.mark.parametrize("cancelled", [False, True])
def test_robotwin_encoder_failure_or_recording_preserves_actions_rng_and_ownership(
        tmp_path, ffmpeg, monkeypatch, cancelled):
    from test_robotwin_candidate_runner import Native, Policy

    class TimedNative(Native):
        def __init__(self):
            super().__init__()
            self.observation_calls = 0

        def reset(self, *args):
            return {**super().reset(*args), "simulation_time": 0.}

        def observation(self):
            self.observation_calls += 1
            return super().observation()

        def step(self, action):
            return {**super().step(action), "simulation_time": self.returned_actions * .2}

    outcomes = []
    for name, executable in [("recorded", ffmpeg), ("encoder_missing", "/missing/ffmpeg")]:
        monkeypatch.setenv("SIM_PLATFORM_FFMPEG", executable)
        root = tmp_path / name
        ledger = RoboTwinAdmissionLedger(root / "ledger.sqlite3")
        state = ledger.bind(execution_id="media-test", configuration_id="stack_blocks_two:easy", eval_seed=0,
            protocol_sha256="a" * 64, configuration_sha256="b" * 64, model_sha256="c" * 64,
            runtime_sha256=hashlib.sha256(robotwin_runner._json(Native.identity)).hexdigest(), max_steps=2)
        native, policy = TimedNative(), Policy()
        result = robotwin_runner.run_candidate(ledger, state["stream_id"], native, policy, root / "results",
            capture=True, outer_run_id="outer-platform-run", cancelled=lambda: cancelled and native.returned_actions == 1)
        outcomes.append((result["outcome"], result["counted"], result["success"], result["returned_actions"],
                         native.observation_calls, policy.export_state()))
        events = [row["document"] for row in ledger.events(state["stream_id"])]
        started = next(row for row in events if row["kind"] == "candidate_started")
        assert started["metadata"]["outer_run_id"] == result["metadata"]["outer_run_id"] == "outer-platform-run"
        assert len(result["references"]) + 1 <= 8
        recorded = result["metadata"]["media"]
        assert recorded["manifest"] in result["references"]
        value = manifest_of(recorded)
        if name == "recorded":
            assert value["clips"] and value["status"] == ("interrupted" if cancelled else "complete")
        else:
            assert value["status"] == "error" and not value["clips"]
    assert outcomes[0] == outcomes[1]


@pytest.mark.parametrize("cancelled", [False, True])
def test_robocasa_media_is_ledger_bound_and_prefix_replay_never_records_again(tmp_path, ffmpeg, monkeypatch, cancelled):
    from test_robocasa_runner import Scenario, SyntheticNative

    original_snapshot, original_step = SyntheticNative.snapshot, SyntheticNative.step

    def snapshot(native):
        return {**original_snapshot(native), "simulation_time": 50. + native.steps * .05}

    def step(native, action):
        return {**original_step(native, action), "simulation_time": 50. + native.steps * .05}

    monkeypatch.setattr(SyntheticNative, "snapshot", snapshot)
    monkeypatch.setattr(SyntheticNative, "step", step)
    scenario = Scenario(tmp_path)
    worker, execution = scenario.worker(capture=True, max_new_cases=1)
    if cancelled:
        worker.cancelled = lambda: execution.step_calls >= 3
    result = worker.run()
    assert result["cursor"] == (0 if cancelled else 1) and execution.step_calls == (3 if cancelled else 6)
    attempt = scenario.ledger.attempts(scenario.stream)[0]
    ref = attempt["metadata"]["media"]["manifest"]
    assert ref in attempt["references"] and attempt["metadata"]["roles"]["media"] == ref["path"]
    recorded = {**attempt["metadata"]["media"], "manifest": {**ref, "path": str(scenario.root / ref["path"])}}
    value = manifest_of(recorded)
    assert value["status"] == ("interrupted" if cancelled else "complete")
    assert value["outer_run_id"] == attempt["owner_id"]
    assert value["clips"][0]["simulation_duration_seconds"] == pytest.approx(.1 if cancelled else .3)
    if cancelled:
        assert result["status"] == "cancelled" and not attempt["completed"] and value["partial"]
        return
    files = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in (scenario.root / ref["path"]).parent.iterdir() if path.is_file()}
    resumed, replay = scenario.worker(capture=True, max_actions=6)
    result = resumed.run()
    assert result["replayed_cases"] == 1 and result["replayed_actions"] == replay.step_calls == 6
    assert files == {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in (scenario.root / ref["path"]).parent.iterdir() if path.is_file()}
