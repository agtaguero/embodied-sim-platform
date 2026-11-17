#!/usr/bin/env python3
"""Run actual native renderers through a running local API and inspect artifacts.

Uses the project's .venv; persists evidence, never uses a mock renderer.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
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
from scripts.validation.http_client import PlatformHTTP


CASES = [
    ("classic-control", "CartPole-v1", "cpu", "controller", 100),
    ("mujoco", "HalfCheetah-v5", "mujoco", "random", 60),
    ("robosuite", "Lift", "mujoco", "random", 40),
    ("maniskill", "PickCube-v1", "sapien", "random", 40),
    ("physics-lab", "cube-drop", "mujoco", "passive", 120),
    ("physics-lab", "cube-drop", "physx", "passive", 120),
    ("physics-lab", "cube-drop", "newton", "passive", 120),
    ("libero", "LIVING_ROOM_SCENE2_put_both_the_alphabet_soup_and_the_tomato_sauce_in_the_basket", "mujoco", "random", 60),
    ("isaaclab", "Isaac-Cartpole-Direct", "physx", "random", 120),
    ("isaaclab", "Isaac-Cartpole-Direct", "newton", "random", 120),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--output", type=Path, default=ROOT / "validation-local/media-http")
    parser.add_argument("--auth-token-file", type=Path, help="Access token file for the target platform instance")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--cpu-only", action="store_true")
    selection.add_argument("--benchmark", action="append", choices=sorted({case[0] for case in CASES}))
    args = parser.parse_args()
    client = PlatformHTTP(args.url, args.auth_token_file)
    args.output.mkdir(parents=True, exist_ok=True)

    def request(path, body=None, headers=None):
        return client.open('/api' + path, body=body, headers=headers)

    def get(path):
        with request(path) as response:
            return json.loads(response.read())

    evidence = []
    cases = CASES[:1] if args.cpu_only else [case for case in CASES if not args.benchmark or case[0] in args.benchmark]
    for benchmark, task, backend, policy, steps in cases:
        spec = dict(benchmark_id=benchmark, task_id=task, backend_id=backend, policy_id=policy,
                    episodes=1, max_steps=steps, seed=42, capture_mode="video", max_wall_seconds=600)
        with request("/runs", spec) as response:
            run = json.loads(response.read())
        run_id = run["id"]
        print(f"{benchmark}/{backend}: {run_id}", flush=True)
        seen = set()
        deadline = time.monotonic() + 650
        while run["status"] in {"queued", "running"}:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Run {run_id} exceeded HTTP validation deadline")
            manifest = get(f"/runs/{run_id}/media")
            if manifest.get("latest_frame"):
                seen.add(manifest["latest_frame"]["sequence"])
            time.sleep(0.2)
            run = get(f"/runs/{run_id}")
        if run["status"] != "succeeded":
            raise RuntimeError(f"{benchmark}/{backend}: {run.get('error')}")
        manifest = get(f"/runs/{run_id}/media")
        assert manifest["status"] == "complete" and len(manifest["clips"]) == 1
        folder = args.output / run_id
        folder.mkdir(exist_ok=True)
        with request(f"/runs/{run_id}/artifacts/preview.jpg") as response:
            preview = response.read()
            assert response.headers["Cache-Control"] == "no-store"
        preview_path = folder / "preview.jpg"
        preview_path.write_bytes(preview)
        pixels = np.array(Image.open(preview_path).convert("RGB"))
        assert pixels.shape == (480, 640, 3) and pixels.std() > 3, "Blank or invalid native frame"
        clip = manifest["clips"][0]
        with request(f"/runs/{run_id}/artifacts/{clip['file']}") as response:
            data = response.read()
        video = folder / clip["file"]
        video.write_bytes(data)
        with request(f"/runs/{run_id}/artifacts/{clip['file']}", headers={"Range": "bytes=0-127"}) as response:
            assert response.status == 206 and response.read() == data[:128]
        decoded = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", str(video),
                                  "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                                 capture_output=True, check=True, timeout=60)
        frame_size = 640 * 480 * 3
        assert len(decoded.stdout) == clip["frames"] * frame_size, "Encoded frame count mismatch"
        frames = np.frombuffer(decoded.stdout, dtype=np.uint8).reshape(-1, 480, 640, 3)
        movement = float(np.mean(np.abs(frames[0].astype(float) - frames[-1].astype(float))))
        assert movement > 0.01, "Native recording did not reflect changing simulation state"
        evidence.append({"run_id": run_id, "spec": spec, "media": manifest,
                         "preview_sequences_observed": sorted(seen), "range_seek_verified": True,
                         "decoded_frames": len(frames), "first_last_mean_pixel_difference": movement,
                         "result": run["result"]})
        (args.output / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
        print(f"  passed: {clip['frames']} H.264 frames, {clip['duration_seconds']:.2f}s, motion={movement:.3f}", flush=True)
    print(f"Verified {len(evidence)} native renderers through HTTP", flush=True)


if __name__ == "__main__":
    main()
