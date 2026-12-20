#!/usr/bin/env python3
"""Submit native video smoke tests or recheck an existing single-episode Run with GET only."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import tempfile
import time

import imageio_ffmpeg
import numpy as np
from PIL import Image


ROOT = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / ".sim-platform-root").is_file()
    or ((parent / "local_platform").is_dir() and (parent / "scripts").is_dir())
)
sys.path.insert(0, str(ROOT))
from local_platform.runs.media_api import MAX_PREVIEW_BYTES, MediaManifest
from scripts.validation.http_client import PlatformHTTP


CASES = [
    ("maniskill", "PickCube-v1", "sapien", "random", 40),
    ("libero", "LIVING_ROOM_SCENE2_put_both_the_alphabet_soup_and_the_tomato_sauce_in_the_basket", "mujoco", "random", 60),
]


def run_identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{16}", value):
        raise ValueError("Expected a 16-character Run ID")
    return value


def decode(video, clip):
    # Read all frames but retain only the first and last. Long recordings can
    # expand far beyond the memory budget when decoded to raw RGB.
    frames = imageio_ffmpeg.read_frames(str(video), input_params=["-protocol_whitelist", "file", "-f", "mov"])
    with closing(frames):
        info = next(frames)
        if info["codec"] != "h264" or info["size"] != (clip.width, clip.height):
            raise ValueError("Video encoding or dimensions do not match the recording")
        count = 0
        for count, frame in enumerate(frames, 1):
            if count > clip.frames:
                raise ValueError("Extra frames in recording")
            if count == 1:
                first = frame
        if count != clip.frames or count < 2:
            raise ValueError("Missing frames in recording")
        movement = float(np.mean(np.abs(np.frombuffer(first, np.uint8).astype(float) - np.frombuffer(frame, np.uint8))))
    if not movement > 0.01:
        raise ValueError("Recording did not reflect a changing simulation state")
    return count, movement


def inspect_run(client, folder, run_id, spec=None):
    prefix = "/api/runs/" + run_identifier(run_id)

    def get(suffix=""):
        with client.open(prefix + suffix) as response:
            row = json.loads(response.read())
        if not suffix and row["id"] != run_id:
            raise ValueError("Unexpected Run identity")
        return row

    seen = set()
    deadline = time.monotonic() + 650
    run = get()
    while run["status"] in {"queued", "running"}:
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Run {run_id} exceeded HTTP validation deadline")
        frame = get("/media").get("latest_frame")
        if frame:
            seen.add(frame["sequence"])
        time.sleep(0.2)
        run = get()
    if run["status"] != "succeeded":
        raise RuntimeError(f"Run {run_id} did not succeed ({run['status']})")
    result = run["result"]
    if (run["episodes"] != 1 or run["capture_mode"] != "video"
            or result.get("validation_kind") != "environment_smoke_test"):
        raise ValueError("Expected one video episode of an environment smoke test")
    if spec and any(run[key] != value for key, value in spec.items()):
        raise ValueError("Run does not match submitted parameters")
    source = result["provenance"]
    if (source.get("is_mock") is not False or source["seed"] != run["seed"]
            or any(source[key] != run[key + "_id"] for key in ("benchmark", "task", "backend", "policy"))):
        raise ValueError("Run provenance mismatch")

    manifest = get("/media")
    media = MediaManifest.model_validate(manifest)
    if (media.mode != "video" or media.status != "complete" or len(media.clips) != 1
            or media.latest_frame is None or media.latest_frame.episode != 1 or media.frame_count < 1):
        raise ValueError("Expected a complete single-episode media manifest")
    clip = media.clips[0]
    if clip.episode != 1 or clip.file != "episode-0001.mp4" or (clip.width, clip.height) != (640, 480):
        raise ValueError("Unexpected smoke recording layout")
    output = folder / run_id
    output.mkdir()
    with client.open(prefix + "/artifacts/preview.jpg") as response:
        preview = response.read(MAX_PREVIEW_BYTES + 1)
        if response.headers["Cache-Control"] != "no-store" or len(preview) > MAX_PREVIEW_BYTES:
            raise ValueError("Invalid preview response")
    preview_path = output / "preview.jpg"
    preview_path.write_bytes(preview)
    with Image.open(preview_path) as image:
        if image.format != "JPEG" or image.size != (640, 480) or np.asarray(image.convert("RGB")).std() <= 3:
            raise ValueError("Blank or invalid preview")
    path = prefix + "/artifacts/" + clip.file
    video = output / clip.file
    digest = sha256()
    with client.open(path) as response, video.open("xb") as stream:
        while chunk := response.read(1024 * 1024):
            if stream.tell() + len(chunk) > 512 * 1024 * 1024:
                raise ValueError("Oversized recording")
            stream.write(chunk)
            digest.update(chunk)
        size = stream.tell()
    with client.open(path, headers={"Range": "bytes=0-127"}) as response, video.open("rb") as stream:
        if (response.status != 206 or response.headers["Content-Range"] != f"bytes 0-127/{size}"
                or response.read(129) != stream.read(128)):
            raise ValueError("Range read did not match recording")
    count, movement = decode(video, clip)
    return dict(run_id=run_id, spec=spec, submitted=spec is not None, media=manifest, preview_sequences_observed=sorted(seen),
                preview_sha256=sha256(preview).hexdigest(), video_sha256=digest.hexdigest(), range_seek_verified=True,
                decoded_frames=count, first_last_mean_pixel_difference=movement, result=result)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--output", type=Path, help="New directory for local evidence")
    parser.add_argument("--auth-token-file", type=Path, help="Access token file for the target platform instance")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--run-id", type=run_identifier, help="GET an existing Run, never submit a new task")
    selection.add_argument("--benchmark", action="append", choices=sorted({case[0] for case in CASES}))
    args = parser.parse_args(argv)
    client = PlatformHTTP(args.url, args.auth_token_file)
    output = args.output
    if output is None:
        parent = ROOT / "validation-local/media-http"
        parent.mkdir(parents=True, exist_ok=True)
        output = Path(tempfile.mkdtemp(dir=parent))
    else:
        output.mkdir(parents=True)
    print(f"Local evidence directory {output}", flush=True)
    evidence = []
    if args.run_id:
        evidence.append(inspect_run(client, output, args.run_id))
    else:
        for benchmark, task, backend, policy, steps in CASES:
            if args.benchmark and benchmark not in args.benchmark:
                continue
            spec = dict(benchmark_id=benchmark, task_id=task, backend_id=backend, policy_id=policy,
                        episodes=1, max_steps=steps, seed=42, capture_mode="video", max_wall_seconds=600)
            with client.open("/api/runs", body=spec) as response:
                run_id = run_identifier(json.loads(response.read())["id"])
            print(f"Checking {benchmark}/{backend} Run {run_id}", flush=True)
            evidence.append(inspect_run(client, output, run_id, spec))
    (output / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
    print(f"Verified {len(evidence)} native recordings through HTTP", flush=True)


if __name__ == "__main__":
    main()
