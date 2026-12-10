"""Local worker observations for run history. The native result remains authoritative."""
import json
from pathlib import Path
import time

from .input_identity import file_identity
from .serde import atomic_json


def progress_message(message):
    try:
        print(message, flush=True)
    except (OSError, ValueError):
        pass  # A closed output stream must never interrupt native control.


class EpisodeProgress:
    def __init__(self, output, run_id=None):
        self.output = Path(output)
        self.run_id = run_id or self.output.parent.name
        self.sequence = 0
        self.next_update = 0.
        self.step_error = False
        self.journal_error = False

    def step(self, task, index, step):
        now = time.monotonic()
        if self.step_error or (step and now < self.next_update):
            return
        self.next_update = now + 2.
        try:
            atomic_json(self.output / "live-step.json", {"run_id": self.run_id, "task_id": task,
                        "episode_index": index, "sequence_index": self.sequence, "step": step})
        except (OSError, TypeError, ValueError) as error:
            self.step_error = True
            progress_message(f"Live control-step reporting unavailable: {error}")

    def completed(self, task, index, success, *, video=None, camera=None):
        row = {"run_id": self.run_id, "sequence_index": self.sequence, "task_id": task,
               "episode_index": index, "success": success}
        try:
            if video is not None and video.is_file():
                row["video"] = {"path": video.relative_to(self.output).as_posix(), "camera": camera,
                                **file_identity(video)}
        except (OSError, ValueError) as error:
            progress_message(f"Live episode video unavailable: {error}")
        if not self.journal_error:
            try:
                with (self.output / "live-episodes.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, allow_nan=False) + "\n")
            except (OSError, TypeError, ValueError) as error:
                self.journal_error = True
                progress_message(f"Live episode reporting unavailable: {error}")
        self.sequence += 1
        outcome = " · 成功" if success is True else " · 未成功" if success is False else ""
        progress_message(f"{task} · 回合 {index + 1} 已完成{outcome}")
