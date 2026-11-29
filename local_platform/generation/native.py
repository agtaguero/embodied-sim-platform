"""Native expert generation helpers; importing this module never starts an engine.

Each call runs in the selected isolated runtime process. Only registered providers
are dispatched; a recipe cannot supply an import path or executable command.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import random
import time
from pathlib import Path

import numpy as np

MAX_EPISODE_BYTES = 512 * 1024 * 1024

_first_native_step = None


def record_native_step():
    """One wall-clock observation after a real transition, across all candidates in this worker."""
    global _first_native_step
    if _first_native_step is None and os.environ.get("SIM_PLATFORM_EXECUTION_IMAGE"):
        _first_native_step = time.time_ns()
        print(json.dumps({"type": "first_native_step", "unix_ns": _first_native_step}), flush=True)


class CandidateStop(Exception):
    def __init__(self, reason, *, success=False):
        super().__init__(reason)
        self.reason, self.success = reason, success


def candidate_seed(master_seed, index):
    """Stable independent 32-bit seeds, unaffected by rejection or resume order."""
    value = f"native-generation-v1:{int(master_seed)}:{int(index)}".encode()
    return int.from_bytes(hashlib.sha256(value).digest()[:4], "big")


@contextmanager
def isolated_seed(seed, torch=None):
    python_state, numpy_state = random.getstate(), np.random.get_state()
    torch_state = torch.random.get_rng_state() if torch is not None else None
    cuda_states = None
    if torch is not None and torch.cuda.is_initialized():
        cuda_states = torch.cuda.get_rng_state_all()
    random.seed(seed)
    np.random.seed(seed)
    if torch is not None:
        torch.manual_seed(seed)
    try:
        yield
    finally:
        random.setstate(python_state)
        np.random.set_state(numpy_state)
        if torch is not None:
            torch.random.set_rng_state(torch_state)
            if cuda_states is not None:
                torch.cuda.set_rng_state_all(cuda_states)


def array(value):
    if hasattr(value, "detach"):
        value = value.detach().cpu().numpy()
    out = np.asarray(value)
    if out.dtype.hasobject or not np.issubdtype(out.dtype, np.number) and out.dtype != np.bool_:
        raise ValueError("native observation must contain numeric arrays")
    if np.issubdtype(out.dtype, np.floating) and not np.isfinite(out).all():
        raise ValueError("nonfinite native observation or command")
    return out.copy()


def scalar(value):
    data = array(value)
    if data.size != 1:
        raise ValueError("generation only supports one environment")
    return data.item()


def numeric_tree(value, prefix="", *, unbatch=False):
    result = {}
    if isinstance(value, dict):
        for key in sorted(value):
            if not isinstance(key, str) or not key.replace("_", "").replace("-", "").isalnum():
                raise ValueError("unsupported native state field name")
            result.update(numeric_tree(value[key], f"{prefix}_{key}" if prefix else key, unbatch=unbatch))
    else:
        data = array(value)
        if not data.size:
            return result
        if unbatch and data.ndim and data.shape[0] == 1:
            data = data[0]
        result[prefix] = data
    return result


class EpisodeBuffer:
    """Record transitions without a reset ever replacing the terminal frame."""
    def __init__(self, max_steps, max_bytes, deadline):
        self.max_steps, self.max_bytes, self.deadline = int(max_steps), int(max_bytes), deadline
        self.frames, self.commands = [], []
        self.rewards, self.terminated, self.truncated, self.times = [], [], [], [0]
        self.nbytes = 8

    @property
    def steps(self):
        return len(self.commands)

    def check(self):
        if self.terminated and (self.terminated[-1] or self.truncated[-1]):
            raise CandidateStop("episode_already_completed")
        if time.monotonic() >= self.deadline:
            raise CandidateStop("wall_time_budget")
        if self.steps >= self.max_steps:
            raise CandidateStop("step_budget")

    def _account(self, values):
        amount = sum(v.nbytes for v in values.values())
        if self.nbytes + amount > self.max_bytes:
            raise CandidateStop("byte_budget")
        self.nbytes += amount

    def reset(self, frame):
        if self.frames:
            raise ValueError("an expert must not reset within a candidate")
        self.check()
        frame = {k: array(v) for k, v in frame.items()}
        self._account(frame)
        self.frames.append(frame)

    def append(self, command, frame, reward, terminated, truncated, sim_time_ns):
        if not self.frames:
            raise ValueError("record reset before a transition")
        if self.terminated and (self.terminated[-1] or self.truncated[-1]):
            raise ValueError("cannot step a completed episode")
        if not np.isfinite(float(reward)):
            raise ValueError("nonfinite reward")
        frame = {k: array(v) for k, v in frame.items()}
        command = {k: array(v) for k, v in command.items()}
        if set(frame) != set(self.frames[0]):
            raise ValueError("native observation schema changed within an episode")
        if self.commands and set(command) != set(self.commands[0]):
            raise ValueError("native command schema changed within an episode")
        if int(sim_time_ns) <= self.times[-1]:
            raise ValueError("native simulation time must advance")
        self._account({**frame, **command, "_transition": np.zeros(14, dtype=np.uint8)})
        self.frames.append(frame)
        self.commands.append(command)
        self.rewards.append(float(reward))
        self.terminated.append(bool(terminated))
        self.truncated.append(bool(truncated))
        self.times.append(int(sim_time_ns))
        if len(self.commands) == 1:
            record_native_step()

    def finish(self):
        if not self.steps:
            raise CandidateStop("empty_trajectory")
        self.terminated[-1], self.truncated[-1] = True, False
        out = {key: np.stack([frame[key] for frame in self.frames]) for key in self.frames[0]}
        out.update({key: np.stack([command[key] for command in self.commands]) for key in self.commands[0]})
        out.update(rewards=np.asarray(self.rewards, dtype=np.float32),
                   terminated=np.asarray(self.terminated, dtype=np.bool_),
                   truncated=np.asarray(self.truncated, dtype=np.bool_),
                   sim_time_ns=np.asarray(self.times, dtype=np.int64))
        return out


def generation_loop(spec, output_dir, emit, run_candidate, *, torch=None):
    """Bounded candidate ledger shared by both native backends.

run_candidate returns (arrays, profile, quality, provenance). Runtime-level
failures are recorded and never become successful synthetic demonstrations.
"""
    from local_platform.data_assets.dataset import write_episode

    request, recipe = spec["request"], spec["recipe"]
    resume = spec.get("resume", {})
    completed = set(resume.get("completed_indices", []))
    accepted = int(resume.get("accepted_episodes", 0))
    started = time.monotonic()
    deadline = started + float(request["max_wall_seconds"])
    output_dir = Path(output_dir)
    max_bytes = int(request["max_bytes"])
    # Resume copies are already present; count them rather than granting a new
    # allowance on each retry. Large native temporary files are not produced.
    used_bytes = sum(path.stat().st_size for path in (output_dir / "episodes").glob("*") if path.is_file())
    reports, stopped = [], "candidate_budget"
    for index in range(int(request["max_candidates"])):
        if accepted >= int(request["target_episodes"]):
            stopped = "target_reached"
            break
        if index in completed:
            continue
        if time.monotonic() >= deadline:
            stopped = "wall_time_budget"
            break
        if used_bytes >= max_bytes:
            stopped = "byte_budget"
            break
        seed = candidate_seed(request["seed"], index)
        candidate_id = f"candidate-{index:06d}"
        report = dict(candidate_id=candidate_id, index=index, seed=seed, status="rejected")
        emit("progress", candidate_id=candidate_id, index=index, seed=seed,
             accepted_episodes=accepted, target_episodes=int(request["target_episodes"]),
             max_candidates=int(request["max_candidates"]))
        try:
            episode_budget = min(MAX_EPISODE_BYTES, max_bytes - used_bytes)
            with isolated_seed(seed, torch):
                arrays, profile, quality, provenance = run_candidate(index, seed, deadline, episode_budget)
            if time.monotonic() >= deadline:
                raise CandidateStop("wall_time_budget")
            if not quality.get("native_success"):
                raise CandidateStop("native_task_failure")
            quality = dict(quality, accepted=True)
            metadata = dict(task_id=recipe["task_id"], profile=profile, quality=quality,
                            source_family_id="family-" + hashlib.sha256(
                                f"{spec['sha256']}:{candidate_id}".encode()).hexdigest(),
                            split=request.get("split", "TRAIN"),
                            provenance={**provenance, "generation_spec_sha256": spec["sha256"],
                                        "recipe_id": recipe["id"], "generator_release": recipe.get("release"),
                                        "candidate_id": candidate_id, "candidate_index": index, "seed": seed})
            relative = write_episode(output_dir, candidate_id, arrays, metadata, max_bytes=episode_budget)
            current_bytes = sum(path.stat().st_size for path in (output_dir / "episodes").glob("*") if path.is_file())
            if current_bytes > max_bytes:
                # Only remove this not-yet-published candidate's own files.
                for suffix in (".json", ".npz"):
                    (output_dir / "episodes" / (candidate_id + suffix)).unlink(missing_ok=True)
                raise CandidateStop("byte_budget")
            used_bytes = current_bytes
            accepted += 1
            report.update(status="accepted", episode_path=relative, quality=quality,
                          steps=int(len(arrays["rewards"])))
        except CandidateStop as exc:
            report.update(reason=exc.reason)
        except Exception as exc:
            report.update(reason="native_execution_error", error_type=type(exc).__name__,
                          detail=str(exc)[:1000])
        reports.append(report)
        emit("candidate", **report)
        if report.get("reason") in {"wall_time_budget", "byte_budget"}:
            stopped = report["reason"]
            break
    if accepted >= int(request["target_episodes"]):
        stopped = "target_reached"
    return {"candidates": reports, "stopped_reason": stopped,
            "accepted_episodes": accepted, "elapsed_seconds": time.monotonic() - started,
            "episode_bytes": used_bytes}
