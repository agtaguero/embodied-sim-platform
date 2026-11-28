"""Publish sampled, already-returned RoboCasa Gym observations for the workbench."""
import base64
from io import BytesIO
import logging
from math import ceil

import numpy as np

from local_platform.native.serde import atomic_json

from .io import CAMERAS, STATE_FIELDS

SCHEMA = "robocasa-live-observations.v1"
CAMERA = CAMERAS[0]
POSITION = STATE_FIELDS[0][0]
MAX_POINTS = 200


class SampledObservations:
    def __init__(self, output, task_id, horizon):
        self.directory = output / "observations"
        self.task_id = task_id
        self.horizon = horizon
        # Reserve one sample for reset and one for an off-stride final step.
        self.stride = max(5, ceil(horizon / (MAX_POINTS - 2)))
        self.disabled = set()

    def reset(self, observation, episode_index):
        self.episode_index = episode_index
        self.step = 0
        self.points = []
        self.first_success_step = None
        self.capture(observation)

    def advance(self, observation, success):
        self.step += 1
        first_success = success and self.first_success_step is None
        if first_success:
            self.first_success_step = self.step
        if self.step <= self.horizon and (self.step % self.stride == 0 or first_success or self.step == self.horizon):
            self.capture(observation)
        elif first_success:
            self.capture(observation, trajectory_only=True)

    def capture(self, observation, *, trajectory_only=False):
        for publish in ((self.write_trajectory,) if trajectory_only else (self.write_trajectory, self.write_preview)):
            if publish in self.disabled:
                continue
            try:
                publish(observation)
            except Exception:
                # Report a diagnostic failure once per channel and task. The
                # upstream evaluator still owns success, actions and recording.
                self.disabled.add(publish)
                logging.exception("RoboCasa %s stopped for task %s at episode %d, step %d",
                                  publish.__name__, self.task_id, self.episode_index, self.step)

    def write_trajectory(self, observation):
        if self.step <= self.horizon:
            position = np.asarray(observation[POSITION])
            if position.shape != (3,) or position.dtype.kind not in "fiu" or not np.isfinite(position).all():
                raise ValueError(f"Invalid native observation {POSITION}")
            self.points.append({"step": self.step, "values": position.tolist()})
        folder = self.directory / self.task_id
        folder.mkdir(parents=True, exist_ok=True)
        atomic_json(folder / f"episode-{self.episode_index:04d}.json", {
            "schema": "robocasa-observation-trajectory.v1", "task_id": self.task_id,
            "episode_index": self.episode_index, "source": POSITION, "frame": "robot_base",
            "units": "m", "points": self.points, "first_success_step": self.first_success_step,
        })

    def write_preview(self, observation):
        from PIL import Image

        pixels = np.asarray(observation[CAMERA])
        if pixels.shape != (256, 256, 3) or pixels.dtype != np.uint8:
            raise ValueError(f"Invalid native RGB observation {CAMERA}")
        jpeg = BytesIO()
        Image.fromarray(pixels).save(jpeg, "JPEG", quality=82)
        self.directory.mkdir(parents=True, exist_ok=True)
        # Include pixels and frame identity in a single atomic replacement so a
        # polling reader can never attribute a newer frame to a previous episode.
        atomic_json(self.directory / "latest.json", {
            "schema": "robocasa-observation-preview.v1", "task_id": self.task_id,
            "episode_index": self.episode_index, "step": self.step, "camera": CAMERA,
            "jpeg_base64": base64.b64encode(jpeg.getvalue()).decode("ascii"),
        })
