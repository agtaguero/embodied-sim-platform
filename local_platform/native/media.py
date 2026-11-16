"""Bounded RGB previews and atomic, simulation-time H.264 episode clips."""
from __future__ import annotations

import io
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile

from .cpu_resources import assigned_cpu_threads
from local_platform.native.environment import allowed_environment


class MediaRecorder:
    def __init__(self, output_dir, mode="none", *, fps=20, width=640, height=480,
                 ffmpeg_path=None, max_frames=12000, max_total_bytes=256 * 1024 * 1024):
        if mode not in {"none", "preview", "video"}:
            raise ValueError("capture_mode must be none, preview, or video")
        if not 1 <= fps <= 60 or min(width, height) < 2 or width % 2 or height % 2:
            raise ValueError("Invalid media frame rate or even image dimensions")
        if max_frames < 1 or max_total_bytes < 1:
            raise ValueError("Media budgets must be positive")
        self.directory = Path(output_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.mode, self.enabled = mode, mode != "none"
        self.fps, self.width, self.height = fps, width, height
        self.max_frames, self.max_total_bytes = max_frames, max_total_bytes
        self.ffmpeg = ffmpeg_path or os.environ.get("SIM_PLATFORM_FFMPEG")
        self.manifest = {"mode": mode, "status": "waiting" if self.enabled else "disabled",
                         "frame_count": 0, "clips": [], "fps": fps,
                         "width": width, "height": height, "time_basis": "simulation",
                         "max_frames": max_frames, "max_total_bytes": max_total_bytes}
        self._episode = None
        self._process = self._stderr = self._temporary = None
        self._last_rgb = None
        self._time = -1.0
        self._episode_samples = self._episode_frames = self._encoded_frames = 0
        self._completed_bytes = 0
        self._closed = False
        self._write_manifest()

    def _atomic(self, filename, data):
        target = self.directory / filename
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_bytes(data)
        temporary.replace(target)

    def _write_manifest(self):
        self._atomic("media.json", json.dumps(self.manifest, ensure_ascii=False, allow_nan=False).encode())

    def start_episode(self, episode):
        if not self.enabled:
            return
        if self._closed or self._episode is not None or not isinstance(episode, int) or episode < 1:
            raise RuntimeError("Invalid media episode lifecycle")
        if any(clip["episode"] == episode for clip in self.manifest["clips"]):
            raise RuntimeError("Media episode already finalized")
        self._episode, self._time = episode, -1.0
        self._episode_samples = self._episode_frames = 0
        self._last_rgb = None

    def should_capture(self, simulation_time):
        if not self.enabled or self._closed:
            return False
        if not math.isfinite(simulation_time) or simulation_time < 0:
            raise ValueError("Media simulation time must be finite and nonnegative")
        return self._time < 0 or simulation_time + 1e-9 >= (math.floor(self._time * self.fps + 1e-8) + 1) / self.fps

    def _start_encoder(self):
        if not self.ffmpeg or not Path(self.ffmpeg).is_absolute() or not os.access(self.ffmpeg, os.X_OK):
            raise RuntimeError("Video recording requires an executable absolute SIM_PLATFORM_FFMPEG path")
        self._temporary = self.directory / f"episode-{self._episode:04d}.mp4.tmp"
        self._stderr = tempfile.TemporaryFile()
        threads = str(assigned_cpu_threads())
        argv = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
                "-pixel_format", "rgb24", "-video_size", f"{self.width}x{self.height}",
                "-framerate", str(self.fps), "-i", "pipe:0", "-an", "-c:v", "libx264",
                "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-threads", threads,
                "-filter_threads", threads,
                "-movflags", "+faststart", "-f", "mp4", str(self._temporary)]
        # Inherit the worker process group so cancellation also kills the encoder.
        self._process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                         stderr=self._stderr, env=allowed_environment())

    def _encoder_error(self):
        if self._stderr is None:
            return ""
        self._stderr.seek(0, 2)
        self._stderr.seek(max(0, self._stderr.tell() - 2000))
        return self._stderr.read().decode("utf-8", errors="replace")

    def _write_frame(self, data):
        if self._encoded_frames >= self.max_frames:
            raise RuntimeError("Video frame budget exceeded")
        if self._process.poll() is not None:
            raise RuntimeError("Video encoder stopped: " + self._encoder_error())
        self._process.stdin.write(data)
        self._episode_frames += 1
        self._encoded_frames += 1

    def _check_bytes(self, preview_bytes=None):
        preview = self.directory / "preview.jpg"
        size = len(preview_bytes) if preview_bytes is not None else (preview.stat().st_size if preview.exists() else 0)
        if self._temporary is not None and self._temporary.exists():
            size += self._temporary.stat().st_size
        if self._completed_bytes + size > self.max_total_bytes:
            raise RuntimeError("Media byte budget exceeded")

    def capture(self, rgb, *, step, simulation_time):
        if not self.enabled:
            return
        try:
            if self._episode is None or self._closed:
                raise RuntimeError("No active media episode")
            if simulation_time + 1e-9 < self._time:
                raise ValueError("Media simulation time cannot move backwards")
            if not self.should_capture(simulation_time):
                return
            if self.manifest["frame_count"] >= self.max_frames:
                raise RuntimeError("Preview frame budget exceeded")
            import numpy as np
            from PIL import Image, ImageOps
            frame = np.asarray(rgb)
            if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] not in (3, 4) or min(frame.shape[:2]) < 1:
                raise ValueError("Native renderer must return a nonempty uint8 RGB/RGBA image")
            source = Image.fromarray(np.ascontiguousarray(frame[:, :, :3]))
            fitted = ImageOps.contain(source, (self.width, self.height), Image.Resampling.BILINEAR)
            image = Image.new("RGB", (self.width, self.height))
            image.paste(fitted, ((self.width - fitted.width) // 2, (self.height - fitted.height) // 2))
            jpeg = io.BytesIO()
            image.save(jpeg, "JPEG", quality=82)
            preview = jpeg.getvalue()
            self._check_bytes(preview)
            if self.mode == "video":
                if self._process is None:
                    self._start_encoder()
                data = image.tobytes()
                # Hold the previous state between native samples to retain simulation duration.
                target = int(math.floor(simulation_time * self.fps + 1e-8))
                while self._episode_frames < target:
                    self._write_frame(self._last_rgb or data)
                self._write_frame(data)
                self._last_rgb = data
            self._atomic("preview.jpg", preview)
            self._time = float(simulation_time)
            self._episode_samples += 1
            self.manifest["frame_count"] += 1
            self.manifest.update(status="recording", latest_frame={"file": "preview.jpg", "episode": self._episode,
                                 "step": int(step), "sequence": self.manifest["frame_count"],
                                 "simulation_time": self._time})
            self._check_bytes()
            self._write_manifest()
        except Exception as exc:
            self.abort(str(exc))
            raise

    def end_episode(self):
        if not self.enabled or self._episode is None:
            return
        try:
            if not self._episode_samples:
                raise RuntimeError("Native renderer produced no frames for the episode")
            if self.mode == "video":
                self._process.stdin.close()
                code = self._process.wait(timeout=30)
                if code:
                    raise RuntimeError(f"Video encoder exited with {code}: " + self._encoder_error())
                self._check_bytes()
                filename = f"episode-{self._episode:04d}.mp4"
                size = self._temporary.stat().st_size
                if not size:
                    raise RuntimeError("Video encoder produced an empty clip")
                self._temporary.replace(self.directory / filename)
                self._completed_bytes += size
                self._temporary = None
                self.manifest["clips"].append({"episode": self._episode, "file": filename,
                    "frames": self._episode_frames, "fps": self.fps,
                    "duration_seconds": self._episode_frames / self.fps, "simulation_duration_seconds": self._time,
                    "width": self.width, "height": self.height})
                self._process = None
                self._stderr.close()
                self._stderr = None
            self._episode = None
            self._last_rgb = None
            self._write_manifest()
        except Exception as exc:
            self.abort(str(exc))
            raise

    def close(self, status="complete"):
        if self._closed:
            if self.enabled and status == "complete" and self.manifest["status"] != "complete":
                raise RuntimeError("Media capture did not complete: " + self.manifest.get("error", self.manifest["status"]))
            return
        if not self.enabled:
            self._closed = True
            return
        if status != "complete":
            self.abort("Media capture interrupted", status=status)
            return
        self.end_episode()
        if not self.manifest["frame_count"]:
            self.abort("Native renderer produced no frames")
            raise RuntimeError("Native renderer produced no frames")
        self.manifest["status"] = "complete"
        self._closed = True
        self._write_manifest()

    def abort(self, error, status="error"):
        if self._closed or not self.enabled:
            return
        if self._process is not None:
            if self._process.poll() is None:
                self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=5)
            if self._process.stdin and not self._process.stdin.closed:
                try:
                    self._process.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
            self._process = None
        if self._stderr is not None:
            self._stderr.close()
            self._stderr = None
        if self._temporary is not None:
            self._temporary.unlink(missing_ok=True)
        self._last_rgb = None
        self._closed = True
        self.manifest.update(status=status, error=str(error)[:2000])
        self._write_manifest()
