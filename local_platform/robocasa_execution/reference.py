"""Call the locked RoboCasa evaluator; only its policy endpoint is replaced.

The original eval_env owns reset, preprocessing, chunk consumption, success,
statistics and video recording. This module never implements an episode loop.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np

from ..evaluation_protocols import get_protocol


def load_evaluator(source):
    source = Path(source).resolve(strict=True)
    protocol = get_protocol("robocasa-target50-pretrain.v2")
    pinned = next(row for row in protocol["sources"] if row["id"] == "robocasa-openpi")
    relative = "examples/robocasa/main.py"
    expected = next(row["sha256"] for row in pinned["files"] if row["path"] == relative)
    path = source / relative
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError("Official RoboCasa evaluator differs from its locked source")
    root = Path(__file__).resolve().parents[2]
    source_spec = json.loads((root / "config/runtime-specs/policy-pi05-robocasa/source.json").read_text())
    client_root = source / "packages/openpi-client/src"
    for row in source_spec["files"]:
        if row["path"].startswith("packages/openpi-client/src/"):
            if hashlib.sha256((source / row["path"]).read_bytes()).hexdigest() != row["sha256"]:
                raise ValueError("Official policy-client source changed: " + row["path"])
    for name, module in tuple(sys.modules.items()):
        if name == "openpi_client" or name.startswith("openpi_client."):
            expected_path = client_root / (name.replace(".", "/") + ("/__init__.py" if name == "openpi_client" else ".py"))
            if Path(getattr(module, "__file__", "")).resolve() != expected_path:
                raise ValueError("Policy client was imported from another source: " + name)
    sys.path.insert(0, str(client_root))
    spec = importlib.util.spec_from_file_location("_robocasa_native_reference", path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # Keep the verified official source tree immutable.
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


class PolicyClient:
    def __init__(self, policy):
        self.policy = policy

    def infer(self, inputs):
        return {"actions": self.policy.predict_native(inputs)}


def task_result(output, task_id, split, episodes):
    """Read native stats and filenames; never infer success from platform actions."""
    roots = list((Path(output) / "evals_1.5" / split / task_id).glob("*/stats.json"))
    if len(roots) != 1:
        raise ValueError("A complete, unique native stats.json is required")
    stats_path = roots[0]
    stats = json.loads(stats_path.read_text())
    if type(stats.get("num_episodes")) is not int or stats["num_episodes"] != episodes:
        raise ValueError("Native episode count differs from the requested trials")
    rows = []
    for index in range(episodes):
        matches = list(stats_path.parent.glob(f"rollout_{index}_*.mp4"))
        if len(matches) != 1 or matches[0].name not in {f"rollout_{index}_success.mp4", f"rollout_{index}_failure.mp4"}:
            raise ValueError("Native episode requires one unambiguous result video")
        video = matches[0]
        if not video.is_file() or video.is_symlink() or not video.stat().st_size:
            raise ValueError("Native result video is missing or empty")
        rows.append({"episode_index": index, "success": video.stem.endswith("_success"),
                     "video": str(video.relative_to(output)), "video_decode_verified": False})
    successes = sum(row["success"] for row in rows)
    if stats.get("success_rate") != successes / episodes:
        raise ValueError("Native stats and per-episode video outcomes disagree")
    return {"task_id": task_id, "split": split, "completed_episodes": episodes,
            "successes": successes, "episodes": rows, "stats": stats,
            "stats_path": str(stats_path.relative_to(output))}


def inspect_sequence(source_path, task_ids, split, seed):
    """Freeze shared runtime bytes once, plus ordered task-specific horizons.

    This is invocation-local reuse, never a cache across preflight or launch.
    The worker independently reconstructs and compares the entire identity.
    """
    from .native import inspect_runtime
    from ..runners.robocasa import catalog
    if split not in {"pretrain", "target"} or type(seed) is not int or not 0 <= seed < 2**32:
        raise ValueError("An explicit native split and uint32 seed are required")
    if not task_ids or len(set(task_ids)) != len(task_ids):
        raise ValueError("A nonempty ordered set of distinct tasks is required")
    registered = {row["id"]: row for row in catalog("robocasa")["tasks"]}
    tasks = []
    for task_id in task_ids:
        task = registered.get(task_id)
        if not task or not task["protocol_available"]:
            raise ValueError(f"No official registered task/split: {task_id}/{split}")
        tasks.append({"task_id": task_id, "horizon": task["max_episode_steps"]})
    source, _, identity = inspect_runtime(source_path, task_ids[0], split)
    runtime = {key: value for key, value in identity.items()
               if key not in {"schema", "task_id", "horizon", "split", "gym_kwargs"}}
    # The original evaluator passes only split/seed, preserving Gym defaults.
    return source, {"schema": "robocasa-official-sequence-runtime.v2", "runtime": runtime,
                    "tasks": tasks, "split": split, "gym_kwargs": {"split": split, "seed": seed},
                    "constructor": "unchanged upstream Gym defaults except split and seed"}


def evaluate(source_path, evaluator_source, configurations, policy, output, *, split="pretrain", seed=7,
             expected_identities=None):
    """One original task sequence with continuous native NumPy and policy RNG.

    eval_main's pinned Args lacks the task_soup field it reads. We therefore
    pass the explicitly frozen task list to its unchanged eval_env entry point.
    A retry must restart this whole sequence in fresh native/policy processes.
    """
    from .native import _load
    if split not in {"pretrain", "target"} or type(seed) is not int or not 0 <= seed < 2**32:
        raise ValueError("An explicit native split and uint32 seed are required")
    if not configurations or len({row["task_id"] for row in configurations}) != len(configurations):
        raise ValueError("A nonempty ordered set of distinct tasks is required")
    output = Path(output).resolve(strict=True)
    if (output / "evals_1.5").exists():
        raise ValueError("Native evaluation output must be fresh; old stats cannot skip a task")
    for row in configurations:
        if type(row["episodes"]) is not int or not 1 <= row["episodes"] <= 50:
            raise ValueError("Native num_trials must be in [1,50]")
    source, identity = inspect_sequence(source_path, [row["task_id"] for row in configurations], split, seed)
    if expected_identities is not None and expected_identities != identity:
        raise ValueError("Native RoboCasa runtime changed since preflight")
    gym = _load(source, {**identity["runtime"], **identity["tasks"][0], "split": split})
    evaluator = load_evaluator(evaluator_source)
    client = PolicyClient(policy)
    evaluator._websocket_client_policy = SimpleNamespace(WebsocketClientPolicy=lambda *_: client)
    # Keep the exact Gym environment object. Track construction only to close
    # it if the original function raises before reaching its own close block.
    owned = []
    def make(*args, **kwargs):
        env = gym.make(*args, **kwargs)
        owned.append(env)
        return env
    evaluator.gym = SimpleNamespace(make=make)
    np.random.seed(seed)  # eval_main seeds once before all tasks, never per reset.
    tasks = []
    for row in configurations:
        owned.clear()
        try:
            evaluator.eval_env(row["task_id"], split, str(output), row["episodes"], 224, 5,
                               "owned-stdio-policy", 0, seed)
        except BaseException as error:
            for env in owned:
                try:
                    env.close()
                except Exception as cleanup:
                    raise error from cleanup
            raise
        tasks.append(task_result(output, row["task_id"], split, row["episodes"]))
    return {"schema": "robocasa-native-reference.v1", "tasks": tasks, "seed": seed,
            "split": split, "runtime_identities": identity,
            "completed_episodes": sum(row["completed_episodes"] for row in tasks),
            "successes": sum(row["successes"] for row in tasks),
            "evaluator": "examples/robocasa/main.py:eval_env",
            "official_score_available": False, "reference_pipeline_conformance": "NOT_VERIFIED"}
