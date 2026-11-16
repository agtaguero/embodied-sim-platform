import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from local_platform.native.media import MediaRecorder


@pytest.fixture
def ffmpeg():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def frame(value=90):
    image = np.full((48, 64, 3), value, dtype=np.uint8)
    image[:, :12, 0] = 255
    return image


def manifest(path):
    return json.loads((path / "media.json").read_text())


@pytest.mark.parametrize('cpu_threads', [1, 3])
def test_video_encoding_uses_assigned_cpu_budget(tmp_path, ffmpeg, monkeypatch, cpu_threads):
    monkeypatch.setenv('SIM_PLATFORM_CPU_SLOTS', str(cpu_threads))
    monkeypatch.setenv('SIM_PLATFORM_CPU_THREADS', str(cpu_threads))
    calls = []
    original = subprocess.Popen

    def start(argv, **kwargs):
        calls.append(argv)
        return original(argv, **kwargs)

    monkeypatch.setattr(subprocess, 'Popen', start)
    recorder = MediaRecorder(tmp_path, 'video', ffmpeg_path=ffmpeg, width=64, height=48)
    recorder.start_episode(1)
    recorder.capture(frame(), step=0, simulation_time=0)
    recorder.end_episode()
    recorder.close()
    assert len(calls) == 1
    for option in ('-threads', '-filter_threads'):
        assert calls[0][calls[0].index(option) + 1] == str(cpu_threads)
    assert manifest(tmp_path)['status'] == 'complete'


def test_disabled_capture_never_renders_or_requires_encoder(tmp_path):
    recorder = MediaRecorder(tmp_path)
    recorder.start_episode(1)
    assert not recorder.should_capture(0)
    recorder.capture(None, step=0, simulation_time=0)
    recorder.close()
    assert manifest(tmp_path)["status"] == "disabled"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["media.json"]


def test_preview_is_atomic_and_samples_simulation_time(tmp_path):
    recorder = MediaRecorder(tmp_path, "preview")
    recorder.start_episode(1)
    for step in range(11):
        time = step * .02
        if recorder.should_capture(time):
            recorder.capture(frame(step), step=step, simulation_time=time)
    recorder.end_episode()
    recorder.close()
    info = manifest(tmp_path)
    assert info["status"] == "complete"
    assert info["frame_count"] == 5
    assert info["latest_frame"] == {"file": "preview.jpg", "episode": 1, "step": 10,
                                    "sequence": 5, "simulation_time": .2}
    assert info["clips"] == []
    assert Image.open(tmp_path / "preview.jpg").size == (640, 480)
    assert not list(tmp_path.glob("*.tmp"))


def test_video_clips_finalize_per_episode_and_preserve_simulation_time(tmp_path, ffmpeg):
    recorder = MediaRecorder(tmp_path, "video", ffmpeg_path=ffmpeg, width=64, height=48)
    for episode in (1, 2):
        recorder.start_episode(episode)
        # A native environment slower than the requested FPS must retain elapsed time.
        for step in range(4):
            recorder.capture(frame(30 + step * 40), step=step, simulation_time=step * .1)
        current = manifest(tmp_path)
        assert len(current["clips"]) == episode - 1
        assert not (tmp_path / f"episode-{episode:04d}.mp4").exists()
        recorder.end_episode()
    recorder.close()
    info = manifest(tmp_path)
    assert info["status"] == "complete"
    assert info["frame_count"] == 8
    assert len(info["clips"]) == 2
    for clip in info["clips"]:
        assert clip["frames"] == 7
        assert clip["duration_seconds"] == pytest.approx(.35)
        assert clip["duration_seconds"] - clip["simulation_duration_seconds"] <= 1 / clip["fps"] + 1e-8
        decoded = subprocess.run([ffmpeg, "-v", "error", "-i", str(tmp_path / clip["file"]),
                                  "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                                 capture_output=True, timeout=15)
        assert decoded.returncode == 0, decoded.stderr
        assert len(decoded.stdout) == clip["frames"] * 64 * 48 * 3
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("budget", ["frames", "bytes"])
def test_budget_exhaustion_is_visible_and_cannot_complete(tmp_path, budget):
    recorder = MediaRecorder(tmp_path, "preview", max_frames=1 if budget == "frames" else 10,
                             max_total_bytes=100 if budget == "bytes" else 100000)
    recorder.start_episode(1)
    with pytest.raises(RuntimeError, match="budget exceeded"):
        recorder.capture(frame(), step=0, simulation_time=0)
        recorder.capture(frame(), step=1, simulation_time=.1)
    with pytest.raises(RuntimeError, match="did not complete"):
        recorder.close()
    assert manifest(tmp_path)["status"] == "error"
    assert "budget exceeded" in manifest(tmp_path)["error"]


def test_encoder_failure_does_not_publish_a_clip(tmp_path):
    recorder = MediaRecorder(tmp_path, "video", ffmpeg_path="/bin/false")
    recorder.start_episode(1)
    with pytest.raises((RuntimeError, BrokenPipeError)):
        recorder.capture(frame(), step=0, simulation_time=0)
        recorder.end_episode()
    assert manifest(tmp_path)["status"] == "error"
    assert manifest(tmp_path)["clips"] == []
    assert not list(tmp_path.glob("*.mp4"))
    assert not list(tmp_path.glob("*.tmp"))


def test_interruption_keeps_only_completed_clips(tmp_path, ffmpeg):
    recorder = MediaRecorder(tmp_path, "video", ffmpeg_path=ffmpeg, width=64, height=48)
    recorder.start_episode(1)
    recorder.capture(frame(), step=0, simulation_time=0)
    recorder.end_episode()
    recorder.start_episode(2)
    recorder.capture(frame(), step=0, simulation_time=0)
    recorder.close(status="interrupted")
    info = manifest(tmp_path)
    assert info["status"] == "interrupted"
    assert [clip["episode"] for clip in info["clips"]] == [1]
    assert (tmp_path / "episode-0001.mp4").is_file()
    assert not (tmp_path / "episode-0002.mp4").exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_missing_native_frame_is_an_error(tmp_path):
    recorder = MediaRecorder(tmp_path, "preview")
    recorder.start_episode(1)
    with pytest.raises(ValueError, match="Native renderer"):
        recorder.capture(None, step=0, simulation_time=0)
    assert manifest(tmp_path)["status"] == "error"
    assert manifest(tmp_path)["frame_count"] == 0


def test_worker_finalizes_video_before_native_process_exit(tmp_path, ffmpeg):
    spec = tmp_path / "spec.json"
    output = tmp_path / "output"
    spec.write_text(json.dumps({"benchmark_id": "robocasa", "task_id": "synthetic-task",
                               "backend_id": "mujoco", "policy_id": "zero", "episodes": 1,
                               "max_steps": 1, "seed": 42, "capture_mode": "video"}))
    program = '''
import json, os, sys, types
from pathlib import Path
import numpy as np
from local_platform import worker
spec, output = sys.argv[1:]
directory = Path(output)
def close(*, exit_code):
    media = json.loads((directory / "media.json").read_text())
    assert media["status"] == "complete"
    assert len(media["clips"]) == 1
    assert (directory / media["clips"][0]["file"]).is_file()
    assert (directory / "result.json").is_file()
    os._exit(exit_code)
def run(spec, emit, record, *, media):
    media.start_episode(1)
    media.capture(np.full((48, 64, 3), 100, dtype=np.uint8), step=0, simulation_time=0)
    # Deliberately leave the encoder open: worker owns final shutdown ordering.
    return ([{"episode": 1, "seed": 42, "reward": 0, "steps": 1, "success": True,
              "terminated": False, "truncated": True}], [], {"isaacsim": "6.2.0"}, {})
runner = types.ModuleType("local_platform.runners.robocasa")
runner.run = run
sys.modules[runner.__name__] = runner
sys.argv = ["worker", "--spec", spec, "--output-dir", output]
exit_code = worker.main()
close(exit_code=exit_code)
'''
    result = subprocess.run([sys.executable, "-c", program, str(spec), str(output)],
                            cwd=Path(__file__).resolve().parents[2],
                            env={**os.environ, "SIM_PLATFORM_FFMPEG": ffmpeg},
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert manifest(output)["status"] == "complete"
    assert not list(output.glob("*.tmp"))
