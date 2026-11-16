"""Best-effort recording of native observations already acquired by a runner.

Encoder/storage failures only affect supplementary media, never task outcomes.
Callers own a fresh attempt directory and commit the manifest to their ledger.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
from pathlib import Path

from local_platform.native.media import MediaRecorder

MAX_MEDIA_BYTES = 6 * 1024**2
MAX_MEDIA_FRAMES = 12000


class EpisodeMedia:
    def __init__(self, directory, *, enabled, camera, outer_run_id, width, height,
                 simulation_origin=None, fps=10):
        self.directory = Path(directory)
        self.enabled, self.camera, self.outer_run_id = enabled, camera, outer_run_id
        self.width, self.height, self.fps = width, height, fps
        self.origin = simulation_origin
        self.recorder = None
        self.error = self.stop_reason = None
        self.stopped = False

    def _failure(self, error):
        self.error = f"{type(error).__name__}: {error}"[:2000]
        self.stopped = True
        if self.recorder is not None:
            with contextlib.suppress(Exception):
                self.recorder.abort(self.error)

    def capture(self, rgb, *, step, simulation_time):
        if not self.enabled or self.stopped:
            return
        try:
            if type(simulation_time) not in (int, float) or not math.isfinite(simulation_time):
                raise ValueError("Native observation has no finite simulation time")
            if self.origin is None:
                self.origin = simulation_time
            elapsed = simulation_time - self.origin
            if elapsed < -1e-9:
                raise ValueError("Native observation precedes the episode time origin")
            elapsed = max(0., elapsed)
            if self.recorder is None:
                ffmpeg = os.environ.get("SIM_PLATFORM_FFMPEG")
                if not ffmpeg:
                    import imageio_ffmpeg
                    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
                self.recorder = MediaRecorder(self.directory, "video", fps=self.fps,
                    width=self.width, height=self.height, ffmpeg_path=ffmpeg,
                    max_frames=MAX_MEDIA_FRAMES, max_total_bytes=MAX_MEDIA_BYTES)
                self.recorder.start_episode(1)
            temporary = self.directory / "episode-0001.mp4.tmp"
            # Finalize before hard frame/byte limits so a partial clip survives.
            if (math.floor(elapsed * self.fps + 1e-8) + 1 > MAX_MEDIA_FRAMES
                    or temporary.exists() and temporary.stat().st_size >= MAX_MEDIA_BYTES - 1024**2):
                self.stop_reason, self.stopped = "Media budget reached; task execution continued", True
                self.recorder.close()
                return
            self.recorder.capture(rgb, step=step, simulation_time=elapsed)
        except Exception as error:
            self._failure(error)

    @staticmethod
    def _reference(path):
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_MEDIA_BYTES:
            raise ValueError("Media file is missing or outside its bounded regular-file contract")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
            for block in iter(lambda: stream.read(1024**2), b""):
                digest.update(block)
        return {"path": str(path), "sha256": digest.hexdigest(), "size_bytes": path.stat().st_size}

    def finish(self, *, complete):
        if not self.enabled:
            return None
        try:
            if self.recorder is not None and not self.stopped:
                try:
                    # close/end_episode retains actual frames on cooperative
                    # cancellation; abort would discard unfinished MP4 output.
                    self.recorder.close()
                except Exception as error:
                    self._failure(error)
            manifest = dict(self.recorder.manifest) if self.recorder is not None else {
                "mode": "video", "status": "error", "frame_count": 0, "clips": [],
                "fps": self.fps, "width": self.width, "height": self.height, "time_basis": "simulation"}
            partial = not complete or self.stopped or self.recorder is None
            if self.error:
                manifest.update(status="error", error=self.error)
            elif self.stop_reason or not complete:
                manifest.update(status="interrupted", error=self.stop_reason or "Episode stopped; recorded frames retained")
            elif self.recorder is None:
                manifest.update(status="error", error="No policy observation was available for recording")
            manifest.update(schema="native-evaluation-media.v1", camera=self.camera,
                outer_run_id=self.outer_run_id, partial=partial, simulation_origin=self.origin,
                sampling="existing_policy_observations_only", max_frames=MAX_MEDIA_FRAMES,
                max_total_bytes=MAX_MEDIA_BYTES)
            for clip in manifest["clips"]:
                if clip["file"] != "episode-0001.mp4":
                    raise ValueError("Unexpected episode media filename")
                ref = self._reference(self.directory / clip["file"])
                clip.update({key: ref[key] for key in ("sha256", "size_bytes")})
            if manifest.get("latest_frame"):
                ref = self._reference(self.directory / "preview.jpg")
                manifest["latest_frame"].update({key: ref[key] for key in ("sha256", "size_bytes")})
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / "media.json"
            temporary = self.directory / "media.json.tmp"
            with temporary.open("wb") as stream:
                stream.write(json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                                        ensure_ascii=False, allow_nan=False).encode())
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
            descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            ref = self._reference(path)
            return {"status": manifest["status"], "camera": self.camera, "partial": partial,
                    "manifest": ref, "error": manifest.get("error")}
        except Exception as error:
            self._failure(error)
            return {"status": "error", "camera": self.camera, "partial": True, "error": self.error}
