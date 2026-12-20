"""Exercise the media acceptance client against isolated Run routes and a real short MP4."""

from contextlib import contextmanager
import io
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import imageio_ffmpeg
import numpy as np
import pytest

from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS
from local_platform.native.media import MediaRecorder
from local_platform.runs.api import mount_runs_api
from local_platform.runs.models import RunCreate
from scripts.validation import validate_media_http as media


RUN = "0123456789abcdef"


def test_only_active_renderer_cases_and_no_retired_cpu_submission(monkeypatch):
    assert {row[0] for row in media.CASES} == {"maniskill", "libero"} <= set(ACTIVE_BENCHMARKS)
    monkeypatch.setattr(media, "PlatformHTTP", lambda *a: pytest.fail("unexpected HTTP client"))
    for args in [["--cpu-only"], ["--benchmark", "isaaclab"], ["--run-id", "../legacy"],
                 ["--run-id", RUN, "--benchmark", "libero"]]:
        with pytest.raises(SystemExit) as exc:
            media.main(args)
        assert exc.value.code == 2


@pytest.fixture
def sample(tmp_path, monkeypatch):
    directory = tmp_path / "runs" / RUN
    directory.mkdir(parents=True)
    name, task, backend, policy, steps = media.CASES[0]
    spec = RunCreate(benchmark_id=name, task_id=task, backend_id=backend, policy_id=policy, max_steps=steps,
                     episodes=1, seed=42, capture_mode="video").model_dump()
    run = dict(spec, id=RUN, status="succeeded", result={
        "validation_kind": "environment_smoke_test",
        "provenance": dict(is_mock=False, benchmark=name, task=task, backend=backend, policy=policy, seed=42),
    })
    recorder = MediaRecorder(directory, "video", ffmpeg_path=imageio_ffmpeg.get_ffmpeg_exe())
    recorder.start_episode(1)
    for i in range(4):
        pixels = np.full((480, 640, 3), 30 + i * 50, np.uint8)
        pixels[:, :80, 0] = 250
        recorder.capture(pixels, step=i, simulation_time=i / 20)
    recorder.end_episode()
    recorder.close()
    app = FastAPI()
    calls = []
    options = SimpleNamespace(bad_range=False, first_read_running=False)

    def submit(body, key):
        assert body.model_dump() == spec
        return dict(run, status="queued", result=None)

    mount_runs_api(app, SimpleNamespace(directory=tmp_path, store={RUN: run}, submit=submit))
    with TestClient(app) as client:
        @contextmanager
        def request(path, *, body=None, headers=None):
            response = client.get(path, headers=headers) if body is None else client.post(path, json=body)
            response.raise_for_status()
            if headers and options.bad_range:
                response.headers["Content-Range"] = "bytes 0-127/999999999"
            if options.first_read_running and path == "/api/runs/" + RUN:
                response = type(response)(200, json=dict(run, status="running", result=None), request=response.request)
                options.first_read_running = False
            calls.append((response.request.method, path, response.status_code))
            f = io.BytesIO(response.content)
            f.headers, f.status = response.headers, response.status_code
            with f:
                yield f

        monkeypatch.setattr(media, "PlatformHTTP", lambda *a: SimpleNamespace(open=request))
        yield SimpleNamespace(directory=directory, output=tmp_path / "receipt", run=run, calls=calls, options=options)


@pytest.mark.parametrize("existing", [True, False])
def test_get_only_or_submit_and_decode(sample, existing):
    opts = ["--run-id", RUN] if existing else ["--benchmark", sample.run["benchmark_id"]]
    sample.options.first_read_running = not existing
    args = [*opts, "--output", str(sample.output)]
    media.main(args)
    row, = json.loads((sample.output / "evidence.json").read_bytes())
    assert row["run_id"] == RUN and row["submitted"] is not existing
    assert row["decoded_frames"] == 4 and row["first_last_mean_pixel_difference"] > 1
    assert row["range_seek_verified"] and sample.calls[-1][2] == 206
    assert row["preview_sequences_observed"] == ([] if existing else [4])
    assert sum(m == "POST" for m, _, _ in sample.calls) == (0 if existing else 1)
    for file in ("preview.jpg", "episode-0001.mp4"):
        assert (sample.output / RUN / file).read_bytes() == (sample.directory / file).read_bytes()
    original = list(sample.calls)
    with pytest.raises(FileExistsError):
        media.main(args)
    assert sample.calls == original


@pytest.mark.parametrize("change", ["task", "id", "mock", "frames", "cancelled", "range", "failed"])
def test_mismatched_readback_is_not_accepted(sample, change):
    if change == "frames":
        p = sample.directory / "media.json"
        doc = json.loads(p.read_bytes())
        clip = doc["clips"][0]
        clip["frames"] += 1
        clip["duration_seconds"] = clip["frames"] / clip["fps"]
        p.write_text(json.dumps(doc))
    elif change == "task":
        sample.run["result"]["provenance"]["task"] = "another"
    elif change == "mock":
        sample.run["result"]["provenance"]["is_mock"] = True
    elif change in {"cancelled", "failed"}:
        sample.run["status"] = change
    elif change == "range":
        sample.options.bad_range = True
    else:
        sample.run["id"] = "9999999999999999"
    with pytest.raises((ValueError, RuntimeError)):
        media.main(["--run-id", RUN, "--output", str(sample.output)])
    assert sample.calls and all(m == "GET" for m, _, _ in sample.calls)
    assert not (sample.output / "evidence.json").exists()
