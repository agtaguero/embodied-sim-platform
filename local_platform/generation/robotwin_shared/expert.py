"""Native RoboTwin runtime, capture helpers and two-stage expert collection."""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys
import tempfile

import numpy as np

from ..native import CandidateStop, array, generation_loop


def robot_entities(robot):
    entities = [robot.left_entity]
    if robot.right_entity is not robot.left_entity:
        entities.append(robot.right_entity)
    return entities


def drive_command(entities):
    """Actual configured actuator requests; deliberately never reads qpos."""
    joints = [joint for entity in entities for joint in entity.get_active_joints()]
    return {
        "joint_drive_position": np.concatenate([array(j.get_drive_target()).reshape(-1) for j in joints]).astype(np.float32),
        "joint_drive_velocity": np.concatenate([array(j.get_drive_velocity_target()).reshape(-1) for j in joints]).astype(np.float32),
        "feedforward_force": np.concatenate([array(e.get_qf()).reshape(-1) for e in entities]).astype(np.float32),
    }


def require_unsolved_initial_state(env):
    if bool(env.check_success()):
        raise CandidateStop("initial_state_success")


def observation_frame(env, entities, actors):
    obs = env.get_obs()
    frame = {}
    for name, camera in sorted(obs["observation"].items()):
        if "rgb" not in camera:
            continue
        image = array(camera["rgb"])
        if image.dtype != np.uint8 or image.ndim != 3 or image.shape[-1] != 3:
            raise ValueError("RoboTwin RGB must be uint8 HWC")
        # Fixed, documented nearest-neighbour resize. No MP4 or lossy codec is
        # used as training observations. Preserve the original aspect ratio.
        width = min(128, image.shape[1])
        height = max(1, round(image.shape[0] * width / image.shape[1]))
        ys = np.minimum(np.arange(height) * image.shape[0] // height, image.shape[0] - 1)
        xs = np.minimum(np.arange(width) * image.shape[1] // width, image.shape[1] - 1)
        frame["obs__rgb_" + name] = image[ys[:, None], xs].copy()
    if not any(key.startswith("obs__rgb_") for key in frame):
        raise ValueError("RoboTwin generation requires native RGB cameras")
    frame["obs__joint_position"] = np.concatenate([array(e.get_qpos()) for e in entities]).astype(np.float32)
    frame["obs__joint_velocity"] = np.concatenate([array(e.get_qvel()) for e in entities]).astype(np.float32)
    frame["state__actor_pose_wxyz"] = np.asarray([
        [*actor.get_pose().p, *actor.get_pose().q] for actor in actors], dtype=np.float32).reshape(-1, 7)
    frame["state__robot_base_pose_wxyz"] = np.asarray([
        [*entity.get_root_pose().p, *entity.get_root_pose().q] for entity in entities], dtype=np.float32)
    return frame


class RecordingScene:
    def __init__(self, scene, buffer, command, capture, stride=15):
        self.native, self.buffer, self.command, self.capture = scene, buffer, command, capture
        self.stride, self.physics_steps = int(stride), 0
        self.pending = []

    def __getattr__(self, name):
        return getattr(self.native, name)

    def step(self):
        self.buffer.check()
        commands = self.command()  # Read before advancing; these are requests.
        result = self.native.step()
        self.physics_steps += 1
        self.pending.append(commands)
        if len(self.pending) == self.stride:
            self.flush()
        return result

    def flush(self):
        if not self.pending:
            return
        count = len(self.pending)
        commands = {}
        for key in self.pending[0]:
            values = np.stack([item[key] for item in self.pending])
            padded = np.zeros((self.stride, *values.shape[1:]), dtype=values.dtype)
            padded[:count] = values
            commands["command__" + key] = padded
        mask = np.zeros(self.stride, dtype=np.bool_)
        mask[:count] = True
        commands["command__valid_substeps"] = mask
        self.buffer.append(commands, self.capture(), 0., False, False,
                           round(self.physics_steps * float(self.native.get_timestep()) * 1_000_000_000))
        self.pending.clear()


def _activate(source, cache):
    for name, relative in {"TORCH_EXTENSIONS_DIR": "torch-extensions", "TORCHINDUCTOR_CACHE_DIR": "torch-inductor",
                           "NUMBA_CACHE_DIR": "numba", "MPLCONFIGDIR": "matplotlib"}.items():
        os.environ.setdefault(name, str(cache / "robotwin" / relative))
    import warp
    warp.config.kernel_cache_dir = str(cache / "robotwin/warp")
    sys.path.insert(0, str(source))
    package = importlib.import_module("envs")
    if Path(package.__file__).resolve() != source / "envs/__init__.py":
        raise RuntimeError("RoboTwin generation imported a different native checkout")


def _unstable_error_type(source):
    """Resolve the actual exception from the already verified native checkout."""
    module = importlib.import_module("envs.utils.create_actor")
    expected = Path(source).resolve() / "envs/utils/create_actor.py"
    if Path(module.__file__).resolve() != expected:
        raise RuntimeError("RoboTwin initialization exception came from a different native checkout")
    error = module.UnStableError
    if (not isinstance(error, type) or not issubclass(error, Exception)
            or error.__module__ != module.__name__):
        raise RuntimeError("RoboTwin initialization exception is not its native declaration")
    return error


def _setup_demo(env, unstable_error, emit, candidate_index, **kwargs):
    """Only the official unstable-initial-scene outcome is a candidate rejection.

    Cleanup stays with the caller's existing finally block. Errors in recording,
    planning, success checks or cleanup are never converted by this boundary.
    """
    try:
        env.setup_demo(**kwargs)
    except unstable_error as exc:
        if type(exc) is not unstable_error:
            raise
        # CandidateStop intentionally carries only a stable reason. Preserve the
        # bounded native detail in the existing worker log without changing the
        # shared candidate schema or the global exception policy.
        emit("diagnostic", candidate_id=f"candidate-{candidate_index:06d}", phase="setup_demo",
             reason="unstable_initial_scene", error_type=type(exc).__name__, detail=str(exc)[:1000])
        raise CandidateStop("unstable_initial_scene") from exc


def generate(spec, output_dir, emit):
    from local_platform.generation.robotwin_generation_assets import guarded_generate
    return guarded_generate(spec, output_dir, emit, _generate)


def _generate(spec, output_dir, emit, *, semantic_factory=None):
    from .collection import collect, CONTROL_MODE
    from local_platform.runners.robotwin import source_identity, asset_reason, _configuration
    from local_platform.runners.robocasa import catalog

    recipe, request, execution = spec["recipe"], spec["request"], spec["execution"]
    if recipe.get("method") != "SCRIPT_PLANNER":
        raise ValueError("RoboTwin provider only executes registered native scripted experts")
    if recipe.get("control_mode") != CONTROL_MODE:
        raise ValueError("RoboTwin expert requires the official next-frame action profile")
    task = next((item for item in catalog("robotwin")["tasks"] if item["id"] == recipe["task_id"]), None)
    if task is None:
        raise ValueError("unregistered RoboTwin task expert")
    identity = source_identity(execution["source_path"])
    source = Path(identity["source_path"]).resolve()
    kind = recipe.get("robotwin_task_config", recipe.get("sampling_preset", "clean"))
    reason = asset_reason(source, task, kind)
    if reason:
        raise RuntimeError(reason)
    runtime_root = Path(execution.get("runtime_root", Path(__file__).resolve().parents[3]))
    cache = Path(os.environ.get("SIM_PLATFORM_GENERATION_CACHE") or execution.get("cache_root", runtime_root / ".cache"))
    previous_cwd = Path.cwd()
    previous_path = os.environ.get("PATH")
    os.chdir(source)
    try:
        _activate(source, cache)
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("RoboTwin expert planning requires CUDA")
        if request.get("purpose") == "NATIVE_VALIDATION":
            tools_bin = runtime_root / ".runtimes/tools/bin"
            if not os.access(tools_bin / "ffmpeg", os.X_OK):
                raise RuntimeError("RoboTwin official data collection requires the installed ffmpeg")
            os.environ["PATH"] = str(tools_bin) + os.pathsep + os.environ.get("PATH", "")
        args, _robot = _configuration(source, {"task": task["id"], "robot_id": recipe.get("robot_id"),
                                             "robotwin_task_config": kind, "control_mode": "qpos"})
        native_class = getattr(importlib.import_module("envs." + task["native_id"]), task["native_id"])
        unstable_error = _unstable_error_type(source)
        scratch = Path(output_dir).resolve() / "native-scratch"
        scratch.mkdir(parents=True, exist_ok=True)

        def run_candidate(index, seed, deadline, remaining_bytes):
            def setup(env, **kwargs):
                _setup_demo(env, unstable_error, emit, index, **kwargs)
            with tempfile.TemporaryDirectory(dir=scratch) as temporary:
                arrays, profile, quality, evidence = collect(
                    native_class, args, Path(temporary), seed, request, deadline, remaining_bytes, setup, semantic_factory)
                plan_file = Path("robotwin-plans") / f"candidate-{index:06d}.pkl"
                destination = Path(output_dir) / plan_file
                destination.parent.mkdir(exist_ok=True)
                (Path(temporary) / "_traj_data/episode0.pkl").replace(destination)
                evidence.update(provider=recipe["provider"], source=identity, sampling_preset=kind,
                                dual_arm_path_file=plan_file.as_posix())
                return arrays, profile, quality, evidence
        return generation_loop(spec, output_dir, emit, run_candidate, torch=torch)
    finally:
        os.chdir(previous_cwd)
        if previous_path is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = previous_path
