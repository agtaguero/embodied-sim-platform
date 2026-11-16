"""Worker-only RoboTwin bilateral boundary, preserving the pinned evaluator.

Importing this module does not import SAPIEN, Torch, cuRobo or native envs.
Construct one instance in a dedicated, single-threaded simulation worker. The
caller owns candidate/slot accounting: this adapter never changes a seed.
"""
from __future__ import annotations

from local_platform.native.source_identity import execution_sources
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import importlib
import importlib.util
import importlib.metadata
import json
import math
import os
from pathlib import Path
import random
import sys
import threading
import weakref

from . import io
from .assets import AssetSnapshot, IMPLEMENTATION_FILES

_ACTIVE = None
_ROOT = Path(__file__).resolve().parents[2]
_ASSET_REVISION = "3dc3b798668feb99ac61cc9086d84cbcc3d79186"
_ARCHIVES = {
    "embodiments.zip": [219847741, "85ffeff55a5066def5931224a85cfa3f8abaa1fbf779bd17789a7fb3f85bc789"],
    "objects.zip": [3737778549, "6aa56b3cf1e1064f7c809308144da36b00815f8b137fef2d7e4de856f8becf27"],
    "background_texture.zip": [10970687027, "54ede0fb5b783e0faa2bc98720d3affd6ca3bb9280b225b48c1aafaf31473070"],
}


def platform_sources():
    """Repository code bound into each frozen RoboTwin native runtime identity."""
    names = ["local_platform/robotwin_execution/" + name for name in ("native.py", "io.py", "probe.py", "policy.py", "reference.py")]
    names += ["local_platform/runners/" + name for name in ("robotwin.py", "robocasa.py")]
    names += ["local_platform/" + name for name in ("native/episode_media.py", "native/processes.py", "native/media.py", "runtime_paths.py")]
    names += sorted(path.relative_to(_ROOT).as_posix() for path in (_ROOT / "config/runtime-specs/robotwin").glob("*.json"))
    return execution_sources([*names, *IMPLEMENTATION_FILES])


def renderer_environment(environment):
    from local_platform.native.allocated_resources import renderer_identity
    environment = renderer_identity(environment)
    return {key: environment.get(key) for key in
            ("CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER", "DISPLAY", "LD_LIBRARY_PATH",
             "VK_ICD_FILENAMES", "SAPIEN_DISABLE_RAY_TRACING")}


def _sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024**2), b""):
            digest.update(block)
    return digest.hexdigest()


def _asset_evidence(source, task, difficulty, *, asset_snapshot=None):
    assets = source / "assets"
    receipt = assets / "runtime-assets.json"
    value = json.loads(receipt.read_text())
    required = ["embodiments.zip"]
    if task.get("requires_object_assets", True) or difficulty == "hard":
        required.append("objects.zip")
    if difficulty == "hard":
        required.append("background_texture.zip")
    if value.get("repository") != "TianxingChen/RoboTwin2.0" or value.get("revision") != _ASSET_REVISION:
        raise ValueError("RoboTwin runtime asset receipt identity differs")
    for archive in required:
        marker = assets / (archive + ".revision")
        if (value.get("archives", {}).get(archive) != _ARCHIVES[archive]
                or value.get("completed", {}).get(archive) is not True
                or marker.read_text().strip() != _ASSET_REVISION):
            raise ValueError(f"RoboTwin asset receipt is incomplete: {archive}")
    snapshot = asset_snapshot or AssetSnapshot(source, difficulty)
    embodiment = assets / "embodiments/aloha-agilex"
    files = {}
    for path in sorted(embodiment.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Unbound embodiment symlink: {path}")
        if path.is_file():
            files[str(path.relative_to(source))] = {"bytes": path.stat().st_size, "sha256": _sha(path)}
    if not files:
        raise ValueError("Missing bilateral embodiment files")
    content = snapshot.binding(source, difficulty)
    if asset_snapshot is None:
        snapshot.check()
    return {"content": content, "receipt_path": str(receipt), "receipt_sha256": _sha(receipt), "receipt": value,
            "required_archives": required, "embodiment_files": files,
            "scope": "Fresh complete embodiment/object/condition-specific background and optional texture bytes, with bound local resource references."}


def inspect_runtime(source_path, task_id, difficulty, *, protocol_id="robotwin-easy-hard.v2", asset_snapshot=None):
    """Read pinned files and installed metadata without importing a simulator.

    Both the bounded subprocess probe and the native worker use this exact
    identity. A probe does not demonstrate GPU execution or model admission.
    """
    if difficulty not in {"easy", "hard"}:
        raise ValueError("RoboTwin difficulty must be easy or hard")
    from ..runners import robotwin
    from ..runners.robocasa import catalog

    identity = robotwin.source_identity(source_path)
    source = Path(identity["source_path"])
    tasks = {task["id"]: task for task in catalog("robotwin")["tasks"]}
    if task_id not in tasks:
        raise ValueError(f"Unregistered RoboTwin task: {task_id}")
    task = tasks[task_id]
    kind, split = {"easy": ("clean", "seen"), "hard": ("randomized", "unseen")}[difficulty]
    reason = robotwin.asset_reason(source, task, kind)
    if reason:
        raise RuntimeError(reason)
    from ..evaluation_protocols import get_protocol
    if protocol_id not in {"robotwin-easy-hard.v2", "robotwin-serial-native.v3"}:
        raise ValueError("Unsupported RoboTwin execution protocol")
    descriptor_path = _ROOT / "config/evaluation-protocols" / f"{protocol_id}.json"
    descriptor = get_protocol(protocol_id)
    frozen = descriptor["sources"][0]
    if frozen["revision"] != identity["revision"]:
        raise ValueError("Protocol and native source revisions differ")
    for item in frozen["files"]:
        path = source / item["path"]
        if not path.resolve().is_relative_to(source) or _sha(path) != item["sha256"]:
            raise ValueError(f"Native protocol source digest differs: {item['path']}")
    args, embodiment = robotwin._configuration(source, {"task": task_id, "robotwin_task_config": kind,
                                                       "robot_id": "aloha-agilex", "control_mode": "qpos"})
    if embodiment != "aloha-agilex" or args["eval_instruction"] != split:
        raise ValueError("Native embodiment or instruction split differs")
    if not args["camera"].get("collect_head_camera") or not args["camera"].get("collect_wrist_camera"):
        raise ValueError("All three native cameras must be enabled")
    configuration = next(item for item in descriptor["configurations"]
                         if item["task_id"] == task_id and item["groups"]["difficulty"] == difficulty)
    expected_limit = configuration["max_steps"]
    if expected_limit != task["max_episode_steps"]:
        raise ValueError("Native task catalog and frozen protocol horizons differ")
    implementation = [_ROOT / name for name in platform_sources()]
    identity.update(protocol_id=descriptor["id"], protocol_sha256=descriptor["sha256"],
                    protocol_file_sha256=_sha(descriptor_path),
                    platform_source_sha256={str(path.relative_to(_ROOT)): _sha(path) for path in implementation},
                    python=sys.executable, python_version=sys.version.split()[0],
                    python_executable_sha256=_sha(Path(sys.executable).resolve()),
                    renderer_environment=renderer_environment(os.environ),
                    installed_versions={dist.metadata["Name"].lower(): dist.version
                                        for dist in importlib.metadata.distributions()},
                    protocol_source_files_verified=len(frozen["files"]),
                    runtime_assets=_asset_evidence(source, task, difficulty, asset_snapshot=asset_snapshot),
                    configuration=args, configuration_sha256=hashlib.sha256(
                        json.dumps(args, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                    task_id=task_id, difficulty=difficulty, native_task_config=f"demo_{kind}",
                    instruction_split=split,
                    instruction_generator_test_num=descriptor["execution_contract"]["instruction_generator_test_num"],
                    step_lim=expected_limit,
                    profile=io.PROFILE, state_semantics="native_joint_drive_targets_and_native_gripper_values",
                    physics_counter_origin="After unchanged native setup_demo settling; no added warmup.")
    return source, args, identity, task


def _load(source_path, task_id, difficulty):
    # Only this worker-only half activates GPU/native libraries.
    from ..runners import robotwin
    source, args, identity, task = inspect_runtime(source_path, task_id, difficulty)
    robotwin._activate(source)
    native_class = robotwin._native_class(source, task["native_id"])
    unstable = importlib.import_module("envs.utils.create_actor").UnStableError
    instruction_path = source / "description/utils/generate_episode_instructions.py"
    spec = importlib.util.spec_from_file_location("_robotwin_bound_instructions", instruction_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return source, args, identity, native_class, unstable, module.generate_episode_descriptions


class NativeBoundaryError(RuntimeError):
    """An explicit same-seed failure; accounting/retry decisions belong upstream."""
    def __init__(self, stage, cause, *, seed, slot_index, unstable=False, cleanup_error=None,
                 counters=None, counters_error=None):
        super().__init__(f"{stage}: {type(cause).__name__}: {cause}")
        self.stage, self.seed, self.slot_index = stage, seed, slot_index
        self.unstable, self.cleanup_error, self.counters = unstable, cleanup_error, counters
        self.counters_error = counters_error


class _CountingScene:
    def __init__(self, native):
        self.native, self.steps = native, 0

    def __getattr__(self, name):
        return getattr(self.native, name)

    def step(self):
        result = self.native.step()
        self.steps += 1
        return result


class NativeRoboTwin:
    """One serial simulation worker; no model, candidate selection or RNG replay."""
    def __init__(self, source_path, task_id, difficulty):
        global _ACTIVE
        if difficulty not in {"easy", "hard"}:
            raise ValueError("RoboTwin difficulty must be easy or hard")
        if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
            raise RuntimeError("NativeRoboTwin requires a dedicated single-threaded worker process")
        if _ACTIVE is not None and _ACTIVE() is not None:
            raise RuntimeError("Only one native RoboTwin owner is allowed per worker process")
        self._pid, self._closed, self._env = os.getpid(), False, None
        self.seed = self.slot_index = None
        self.returned_actions = 0
        self._last_counters = {}
        self.task_id, self.difficulty, self.instruction = task_id, difficulty, None
        self.source = Path(source_path).resolve()
        _ACTIVE = weakref.ref(self)
        try:
            with self._cwd():
                (self.source, self.args, self.identity, self._native_class,
                 self._unstable, self._instructions) = _load(source_path, task_id, difficulty)
        except BaseException:
            self._closed = True
            _ACTIVE = None
            raise

    def _guard(self):
        if self._closed or os.getpid() != self._pid:
            raise RuntimeError("Native worker is closed or belongs to another process")
        if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
            raise RuntimeError("Native cwd access requires the exclusive worker main thread")

    @contextmanager
    def _cwd(self):
        self._guard()
        previous = Path.cwd()
        try:
            os.chdir(self.source)
            yield
        finally:
            os.chdir(previous)

    @staticmethod
    def _case(seed, slot_index):
        if type(seed) is not int or not 0 <= seed <= 2**32 - 1:
            raise ValueError("Native seed must be a NumPy uint32 integer")
        if type(slot_index) is not int or not 0 <= slot_index < 100:
            raise ValueError("Native slot_index must be in [0, 99]")

    def _dispose(self):
        env, self._env = self._env, None
        if env is None:
            return None
        errors = []
        try:
            env.close_env(clear_cache=True)
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
        try:
            if getattr(env, "viewer", None) is not None:
                env.viewer.close()
        except Exception as exc:
            errors.append(f"viewer {type(exc).__name__}: {exc}")
        return "; ".join(errors) or None

    def _setup(self, seed, slot_index):
        self.seed, self.slot_index = seed, slot_index
        self.returned_actions = 0
        self._last_counters = {}
        self._env = self._native_class()
        self._env.setup_demo(now_ep_num=slot_index, seed=seed, is_test=True, **deepcopy(self.args))
        try:
            if type(self._env.step_lim) is not int or self._env.step_lim != self.identity["step_lim"]:
                raise ValueError("Native step_lim differs from the frozen full task horizon")
            self._env.scene = _CountingScene(self._env.scene)
            timestep = float(self._env.scene.get_timestep())
            if not math.isfinite(timestep) or timestep <= 0:
                raise ValueError("Native physics timestep must be positive and finite")
        except Exception as exc:
            # Contract failures are configuration-wide, never rejected seeds.
            raise NativeBoundaryError("qualification", exc, seed=seed, slot_index=slot_index) from exc

    def expert(self, seed, slot_index):
        self._case(seed, slot_index)
        result = {"seed": seed, "slot_index": slot_index, "plan_success": False, "check_success": False,
                  "episode_info": None, "info": None, "error": None, "unstable": False, "cleanup_error": None}
        with self._cwd():
            if self._env is not None:
                raise RuntimeError("Close the active evaluation episode before expert screening")
            fatal = None
            try:
                self._setup(seed, slot_index)
                episode_info = self._env.play_once()
                planned = bool(self._env.plan_success)
                result.update(plan_success=planned,
                              check_success=planned and bool(self._env.check_success()),
                              episode_info=deepcopy(episode_info), info=deepcopy(episode_info))
            except Exception as exc:
                if isinstance(exc, NativeBoundaryError) and exc.stage in {"qualification", "evidence"}:
                    fatal = exc
                else:
                    result.update(error=f"{type(exc).__name__}: {exc}", unstable=isinstance(exc, self._unstable))
            finally:
                result["cleanup_error"] = self._dispose()
            if fatal is not None:
                fatal.cleanup_error = result["cleanup_error"]
                raise fatal
            if result["cleanup_error"] and result["error"] is None:
                result["error"] = "expert cleanup failed: " + result["cleanup_error"]
        return result

    def _instruction(self, episode_info, seed):
        split = self.identity["instruction_split"]
        try:
            results = self._instructions(self.task_id, [episode_info.get("info", {})], 100, seed=seed)
            candidates = results[0].get(split)
            if candidates:
                return random.Random(f"{seed}:select").choice(candidates), None
            return self.task_id, f"no_{split}_instruction_candidates"
        except Exception as exc:
            return self.task_id, f"{type(exc).__name__}: {exc}"

    def reset(self, seed, slot_index, episode_info):
        self._case(seed, slot_index)
        stage = "setup"
        with self._cwd():
            cleanup = self._dispose()
            if cleanup:
                raise NativeBoundaryError("close", RuntimeError(cleanup), seed=seed, slot_index=slot_index,
                                          cleanup_error=cleanup)
            try:
                self._setup(seed, slot_index)
                stage = "instruction"
                self.instruction, fallback = self._instruction(episode_info, seed)
                self._env.set_instruction(instruction=self.instruction)
                # The official first get_obs is inside the policy rollout try,
                # after policy prepare/reset. Never move it into setup admission.
                stage = "evidence"
                return {"instruction": self.instruction,
                        "instruction_split": self.identity["instruction_split"],
                        "instruction_fallback_reason": fallback, "seed": seed, "slot_index": slot_index,
                        **self._counter_evidence()}
            except BaseException as exc:
                cleanup = self._dispose()
                if not isinstance(exc, Exception):
                    raise
                if isinstance(exc, NativeBoundaryError) and exc.stage in {"qualification", "evidence"}:
                    exc.cleanup_error = cleanup
                    raise
                raise NativeBoundaryError(stage, exc, seed=seed, slot_index=slot_index,
                                          unstable=isinstance(exc, self._unstable), cleanup_error=cleanup) from exc

    def _counters(self):
        env = self._env
        counters = {"take_action_cnt": int(env.take_action_cnt), "eval_success": bool(env.eval_success),
                "returned_actions": self.returned_actions,
                "step_lim": int(env.step_lim), "physics_steps": env.scene.steps,
                "simulation_time": env.scene.steps * float(env.scene.get_timestep()),
                "terminated": bool(env.eval_success),
                "truncated": not bool(env.eval_success) and env.take_action_cnt >= env.step_lim}
        self._last_counters = counters
        return counters

    def _error(self, stage, cause, *, refresh_counters=True):
        counters_error = None
        counters = {**self._last_counters, "returned_actions": self.returned_actions}
        if refresh_counters:
            try:
                counters = self._counters()
            except Exception as exc:
                counters_error = f"{type(exc).__name__}: {exc}"
        else:
            counters_error = f"{type(cause).__name__}: {cause}"
        return NativeBoundaryError(stage, cause, seed=self.seed, slot_index=self.slot_index,
                                   unstable=isinstance(cause, self._unstable), counters=counters,
                                   counters_error=counters_error)

    def _counter_evidence(self):
        try:
            return self._counters()
        except Exception as exc:
            raise self._error("evidence", exc, refresh_counters=False) from exc

    def step(self, action14):
        targets = io.action(action14)
        with self._cwd():
            if self._env is None:
                raise RuntimeError("Reset a native episode before stepping")
            before = self._counter_evidence()
            if before["terminated"] or before["truncated"]:
                raise RuntimeError("Native episode has already ended")
            try:
                self._env.take_action(targets, action_type="qpos")
            except Exception as exc:
                raise self._error("take_action", exc) from exc
            # Upstream rollout_steps counts normal native returns, independently
            # of physics/native counters or failures in subsequent observation.
            self.returned_actions += 1
            after = self._counter_evidence()
            return {**after, "action_count_delta": after["take_action_cnt"] - before["take_action_cnt"],
                    "physics_steps_delta": after["physics_steps"] - before["physics_steps"]}

    def observation(self):
        with self._cwd():
            if self._env is None:
                raise RuntimeError("Reset a native episode before observing")
            try:
                observed = self._env.get_obs()
                io.observation(observed, self.instruction)
                return observed
            except Exception as exc:
                raise self._error("observation", exc) from exc

    def close(self):
        global _ACTIVE
        if self._closed:
            return
        try:
            with self._cwd():
                error = self._dispose()
                if error:
                    raise NativeBoundaryError("close", RuntimeError(error), seed=self.seed, slot_index=self.slot_index,
                                              cleanup_error=error)
        finally:
            self._closed = True
            if _ACTIVE is not None and _ACTIVE() is self:
                _ACTIVE = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
