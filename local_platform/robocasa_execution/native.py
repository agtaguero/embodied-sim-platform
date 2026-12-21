"""Worker-only official RoboCasa Gym boundary; import never loads an engine.

One instance belongs to one exclusive simulation process. Snapshots contain
initial-state and RNG evidence for episode-boundary reconstruction. They are
not arbitrary controller/contact state checkpoints and do not claim mid-rollout
resume. Model ownership and candidate accounting belong to the worker.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from functools import wraps
import hashlib
import importlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import weakref

from . import io
from ..generation.robocasa_shared import object_scratch
from local_platform.native.environment import allowed_environment

_ROOT = Path(__file__).resolve().parents[2]
_REVISION = "2ce1aecdd76e29b52d32fdb160436c5a3e230b07"
_SUITE_REVISION = "5ce6643f3092639d08f7b0f90ed1c6a84f50552c"
_RESET_LIFECYCLE = "robocasa-egl-hard-reset-cleanup.v1"
_RERENDER_POLICY = "robocasa-existing-context-rgb-readback.v1"
_ACTIVE = None
_POISONED = False


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024**2), b""):
            digest.update(block)
    return digest.hexdigest()


def platform_source_hashes():
    return {"native.py": _sha(__file__), "io.py": _sha(io.__file__),
            "generation/robocasa_shared/object_scratch.py": _sha(object_scratch.__file__)}


@contextmanager
def private_object_xml(source):
    """Scope the upstream MJCF writer to this worker, including implicit constructor resets."""
    from robocasa.models.objects.objects import MJCFObject
    from robocasa.utils import env_utils

    objects = Path(source) / "robocasa/models/assets/objects"
    if not objects.is_dir() or objects.resolve(strict=True) != objects:
        raise ValueError("Expected the registered RoboCasa object directory")
    if env_utils.MJCFObject is not MJCFObject:
        raise ValueError("Unexpected RoboCasa object constructor during evaluation")
    with TemporaryDirectory(prefix="robocasa-evaluation-") as scratch:
        env_utils.MJCFObject = object_scratch.object_factory(MJCFObject, objects, scratch)
        try:
            yield
        finally:
            env_utils.MJCFObject = MJCFObject


def safe_json(value):
    """Strict JSON conversion, never pickle, repr, or an executable payload."""
    import numpy as np
    if isinstance(value, np.ndarray):
        return safe_json(value.tolist())
    if isinstance(value, np.generic):
        return safe_json(value.item())
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("Non-finite snapshot value")
        return value
    if isinstance(value, (list, tuple)):
        return [safe_json(item) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {key: safe_json(item) for key, item in value.items()}
    raise ValueError(f"Unsupported snapshot value: {type(value).__name__}")


def _digest(value):
    return hashlib.sha256(json.dumps(safe_json(value), sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _source_identity(source, package, revision):
    source = Path(source).resolve()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True,
                                       stderr=subprocess.PIPE, timeout=30, env=allowed_environment()).strip()
    if git("rev-parse", "HEAD") != revision:
        raise ValueError(f"Pinned {package} revision differs")
    # Preflight runs on the same sparse checkout later copied into the image.
    # A stat refresh would encode host-specific inode/timestamp data in its index.
    if git("--no-optional-locks", "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=untracked"):
        raise ValueError(f"Pinned {package} tracked source is dirty")
    files = {}
    for folder, directories, names in os.walk(source / package):
        # Large runtime assets are evidenced by the actual episode XML/state,
        # not falsely represented as a freshly hashed full installed asset tree.
        directories[:] = sorted(name for name in directories if name not in {"assets", "__pycache__"})
        for name in sorted(names):
            path = Path(folder) / name
            if path.suffix not in {".py", ".json", ".yaml", ".yml"}:
                continue
            if not path.resolve().is_relative_to(source):
                raise ValueError(f"Source file escapes pinned root: {path}")
            files[str(path.relative_to(source))] = _sha(path)
    if f"{package}/__init__.py" not in files:
        raise ValueError(f"Missing {package} source package")
    return {"path": str(source), "revision": revision, "tracked_source_clean": True,
            "files": files, "files_sha256": _digest(files),
            "hash_scope": "All Python/JSON/YAML package files including local macros, excluding assets/cache."}


def renderer_environment(environment):
    """Effective default renderer identity without changing the launch environment."""
    from local_platform.native.allocated_resources import renderer_identity
    environment = renderer_identity(environment)
    values = {name: environment.get(name) for name in
              ("MUJOCO_GL", "PYOPENGL_PLATFORM", "CUDA_VISIBLE_DEVICES", "MUJOCO_EGL_DEVICE_ID",
               "__EGL_VENDOR_LIBRARY_FILENAMES", "LIBGL_ALWAYS_SOFTWARE")}
    if values["MUJOCO_GL"] is None:
        values["MUJOCO_GL"] = "egl"
    # The pinned EGL import fills an absent or empty value before the next
    # task's inspection. Nonempty explicit values remain evidence, including conflicts.
    if values["MUJOCO_GL"] == "egl" and values["PYOPENGL_PLATFORM"] in (None, ""):
        values["PYOPENGL_PLATFORM"] = "egl"
    return values


def inspect_runtime(source_path, task_id, split):
    """Inspect fixed sources and installed metadata without importing simulators."""
    if split not in {"pretrain", "target"}:
        raise ValueError("RoboCasa split must be pretrain or target")
    source = Path(source_path).resolve()
    from ..runners.robocasa import catalog
    tasks = {item["id"]: item for item in catalog("robocasa")["tasks"]}
    task = tasks.get(task_id)
    # Evaluation scene/object splits are independent of demonstration availability.
    # Official multitask evaluation includes composite_unseen on pretrain scenes,
    # even when those tasks only have target demonstrations in the registry.
    if not task or not task["protocol_available"]:
        raise ValueError(f"No official registered task/split: {task_id}/{split}")
    casa = _source_identity(source, "robocasa", _REVISION)
    suite = _source_identity(source.parent / "robocasa-robosuite-source", "robosuite", _SUITE_REVISION)
    versions = {name: importlib.metadata.version(name)
                for name in ("robocasa", "robosuite", "numpy", "mujoco", "gymnasium")}
    for name, expected in {"robocasa": "1.0.1", "robosuite": "1.5.2", "numpy": "2.2.5", "mujoco": "3.3.1"}.items():
        if versions[name] != expected:
            raise ValueError(f"Pinned runtime {name} must be {expected}, found {versions[name]}")
    config_path = Path(suite["path"]) / "robosuite/controllers/config/robots/default_pandaomron.json"
    config = json.loads(config_path.read_text())
    if config["type"] != "HYBRID_MOBILE_BASE" or config["body_parts"]["arms"]["right"]["type"] != "OSC_POSE":
        raise ValueError("PandaOmron controller configuration differs")
    kwargs = {"robots": "PandaOmron", "split": split, "camera_widths": 256,
              "camera_heights": 256, "enable_render": True,
              "camera_depths": False, "control_freq": 20, "horizon": task["max_episode_steps"]}
    requirements = _ROOT / "config/runtime-specs/robocasa/requirements.txt"
    identity = {"schema": "robocasa-native-identity.v1", "profile": io.PROFILE,
                "source": casa, "robosuite_source": suite, "task_id": task_id, "split": split,
                "horizon": task["max_episode_steps"], "horizon_source": "official_dataset_registry",
                "python": sys.executable, "python_version": sys.version.split()[0],
                "python_executable_sha256": _sha(Path(sys.executable).resolve()),
                "installed_versions": versions, "controller_config": config,
                "installed_distributions": {dist.metadata["Name"].lower(): dist.version
                                            for dist in importlib.metadata.distributions()
                                            if dist.metadata.get("Name")},
                "controller_config_sha256": _sha(config_path), "gym_kwargs": kwargs,
                "requirements_sha256": _sha(requirements),
                "reference_requirements_sha256": _sha(requirements.with_name("reference-requirements.txt")),
                "requirements_drift": [f"gymnasium: installed {versions['gymnasium']}, declared 1.1.1"]
                    if versions["gymnasium"] != "1.1.1" else [],
                "platform_source_sha256": platform_source_hashes(),
                "camera_names": list(io.CAMERAS), "state_order": list(io.STATE_ORDER),
                "action_order": list(io.ACTION_ORDER), "action_dim": 12, "state_dim": 16,
                "control_freq": 20, "extra_warmup_steps": 0,
                "reset_semantics": "Gym constructor reset discarded; explicit episode reset; native ten-control-cycle settling only",
                "reset_lifecycle": {"adapter": _RESET_LIFECYCLE,
                    "scope": "EGL offscreen mjviewer hard resets without onscreen or deterministic reset",
                    "cleanup": "Bind and destroy the previous simulator before the original reset constructs another"},
                "observation_readback": {"adapter": _RERENDER_POLICY,
                    "scope": "Explicit replay-only RGB redraw; existing context; no cached observation update",
                    "orientation": "Official camera sensor convention followed by Gym vertical flip",
                    "guard": "Exact physical/integration state, RNG, control counters, controller goals/interpolators and context identity"},
                "renderer_environment": renderer_environment(os.environ)}
    return source, kwargs, identity


def _destroy_previous_sim(env, egl_context_type):
    global _POISONED
    # Match the upstream close order so a viewer cannot retain the old context.
    env._destroy_viewer()
    context = env.sim._render_context_offscreen
    previous_renderer = weakref.ref(context) if context is not None else None
    if context is not None:
        gl_context = context.gl_ctx
        if type(gl_context) is not egl_context_type:
            raise RuntimeError("Expected the pinned EGL context before hard-reset cleanup")
        gl_context.make_current()
        # MjSim.free must drop the last owned renderer reference while its own
        # context is current. No local renderer may survive into the new reset.
        del gl_context
    del context
    env._destroy_sim()
    if env.sim is not None:
        _POISONED = True
        raise RuntimeError("Old simulator survived hard-reset cleanup")
    if previous_renderer is not None and previous_renderer() is not None:
        _POISONED = True
        raise RuntimeError("Old renderer survived hard-reset cleanup; worker exit required")


def _install_reset_guard(mujoco_env_type, egl_context_type):
    """Adapt only the pinned EGL offscreen path in this single-owner worker."""
    original = mujoco_env_type.reset
    marker = getattr(original, "_robocasa_reset_adapter", None)
    if marker == _RESET_LIFECYCLE:
        if original._robocasa_egl_context_type is not egl_context_type:
            raise RuntimeError("Installed reset adapter has a different EGL implementation")
        return
    if marker is not None:
        raise RuntimeError("Unexpected native reset adapter already installed")

    @wraps(original)
    def reset(env, *args, **kwargs):
        if (env.renderer == "mjviewer" and not env.has_renderer
                and env.has_offscreen_renderer and env.hard_reset
                and not env.deterministic_reset and env.sim is not None):
            _destroy_previous_sim(env, egl_context_type)
        # Failures propagate to the native boundary; never retry or fall back.
        return original(env, *args, **kwargs)

    reset._robocasa_reset_adapter = _RESET_LIFECYCLE
    reset._robocasa_egl_context_type = egl_context_type
    mujoco_env_type.reset = reset


def _load(source, identity):
    """The only engine-loading entry point; caller has claimed worker ownership."""
    sys.path[:0] = [str(source), identity["robosuite_source"]["path"]]
    modules = {}
    for package, root in (("robosuite", identity["robosuite_source"]["path"]), ("robocasa", str(source))):
        module = importlib.import_module(package)
        if Path(module.__file__).resolve() != Path(root) / package / "__init__.py":
            raise ValueError(f"Imported {package} differs from the frozen source")
        modules[package] = module
    gym = importlib.import_module("gymnasium")
    registry = importlib.import_module("robocasa.utils.dataset_registry_utils")
    if registry.get_task_horizon(identity["task_id"]) != identity["horizon"]:
        raise ValueError("Official dataset registry horizon differs from frozen catalog")
    bindings = importlib.import_module("robosuite.utils.binding_utils")
    if bindings._MUJOCO_GL == "egl":
        base = importlib.import_module("robosuite.environments.base")
        egl = importlib.import_module("robosuite.renderers.context.egl_context")
        # Install before gym.make, including its otherwise hidden constructor reset.
        _install_reset_guard(base.MujocoEnv, egl.EGLGLContext)
    return gym


class NativeBoundaryError(RuntimeError):
    def __init__(self, stage, cause, *, seed, steps, native_timestep=None, cleanup_error=None):
        super().__init__(f"{stage}: {type(cause).__name__}: {cause}")
        self.stage, self.seed, self.steps = stage, seed, steps
        self.native_timestep, self.cleanup_error = native_timestep, cleanup_error


class NativeRoboCasa:
    def __init__(self, source_path, task_id, split, seed=7, expected_identity=None, *, initialize_numpy=True,
                 identity_scope="complete"):
        global _ACTIVE, _POISONED
        self._exclusive()
        self._seed(seed)
        if type(initialize_numpy) is not bool:
            raise ValueError("initialize_numpy must explicitly be a boolean")
        if identity_scope not in {"complete", "preconstruction"}:
            raise ValueError("Unknown native identity scope")
        if identity_scope == "preconstruction" and expected_identity is None:
            raise ValueError("Preconstruction scope requires an explicit frozen runtime identity")
        if _POISONED or (_ACTIVE is not None and _ACTIVE() is not None):
            raise RuntimeError("Only one native owner is allowed; failed cleanup requires worker exit")
        self._pid, self._closed, self._faulted = os.getpid(), False, False
        self._env, self._last_observation = None, None
        self.seed, self.steps, self.reset_count = seed, 0, 0
        self.task_id, self.split = task_id, split
        self.initialize_numpy = initialize_numpy
        self.constructor_rng_before = self._rng_snapshot(include_env=False)
        constructing = False
        _ACTIVE = weakref.ref(self)
        try:
            # Set defaults before identity capture; never override a selected renderer.
            os.environ.setdefault("MUJOCO_GL", "egl")
            source, kwargs, self._identity = inspect_runtime(source_path, task_id, split)
            if expected_identity is not None:
                if not isinstance(expected_identity, dict) or any(expected_identity.get(k) != v for k, v in self._identity.items()):
                    raise ValueError("Frozen native runtime identity differs before construction")
                if identity_scope == "preconstruction" and expected_identity != self._identity:
                    raise ValueError("Preconstruction identity must contain exactly the inspected runtime fields")
            gym = _load(source, self._identity)
            import numpy as np
            # Official evaluation seeds the global stream once per seed, then
            # keeps it continuous across tasks. Each task still gets its own
            # Generator seeded by Gym construction. The worker owns this flag.
            if initialize_numpy:
                np.random.seed(seed)
            self.constructor_rng_after_initialization = self._rng_snapshot(include_env=False)
            self._source = source
            with private_object_xml(source):
                constructing = True
                self._env = gym.make(f"robocasa/{task_id}", seed=seed, **deepcopy(kwargs))
                constructing = False
            self.reset_count = 1  # Official Gym __init__ calls env.reset exactly once.
            self._identity["native_contract"] = self._qualify()
            if expected_identity is not None and identity_scope == "complete" and self._identity != expected_identity:
                raise ValueError("Frozen native runtime identity differs after construction")
            self.identity_sha256 = _digest(self._identity)
        except BaseException as exc:
            if constructing:
                # A failed Gym constructor can retain native resources without
                # returning a closable object; only process exit is reliable.
                _POISONED = True
            cleanup = self._dispose()
            self._closed = True
            _ACTIVE = None
            if cleanup:
                raise NativeBoundaryError("construct", exc, seed=seed, steps=0, cleanup_error=cleanup) from exc
            raise

    @property
    def identity(self):
        return deepcopy(self._identity)

    @staticmethod
    def _exclusive():
        if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
            raise RuntimeError("NativeRoboCasa requires a dedicated single-threaded worker process")

    @staticmethod
    def _seed(seed):
        if type(seed) is not int or not 0 <= seed <= 2**32 - 1:
            raise ValueError("Native seed must be a NumPy uint32 integer")

    def _guard(self, *, allow_fault=False):
        self._exclusive()
        if self._closed or os.getpid() != self._pid:
            raise RuntimeError("Native worker is closed or belongs to another process")
        if self._faulted and not allow_fault:
            raise RuntimeError("Native worker faulted; close it and reconstruct at the episode boundary")

    @property
    def _native(self):
        return self._env.unwrapped.env

    def _qualify(self):
        import numpy as np
        env, wrapper = self._native, self._env.unwrapped
        if len(env.robots) != 1 or type(env.robots[0].robot_model).__name__ != "PandaOmron":
            raise ValueError("Official PandaOmron robot required")
        controller = env.robots[0].composite_controller
        parts = {name: list(indices) for name, indices in controller._action_split_indexes.items()}
        expected_dims = {"right": 6, "right_gripper": 1, "base": 3, "torso": 1}
        if (type(controller).__name__ != "HybridMobileBase" or set(parts) != set(expected_dims)
                or any(end - start != expected_dims[name] for name, (start, end) in parts.items())
                or sorted(index for start, end in parts.values() for index in range(start, end)) != list(range(11))):
            raise ValueError("Native composite controller action structure differs")
        if np.asarray(env.action_spec[0]).shape != (12,) or np.asarray(controller.action_limits[0]).shape != (12,):
            raise ValueError("Native control must have exactly 12 dimensions")
        arm = controller.part_controllers["right"]
        if arm.name != "OSC_POSE" or arm.input_type != "delta" or arm.input_ref_frame != "base":
            raise ValueError("Native arm must use OSC_POSE delta control in base coordinates")
        if env.horizon != self._identity["horizon"] or env.control_freq != 20 or not env.ignore_done:
            raise ValueError("Native horizon/control frequency/done semantics differ")
        cameras = [name.removeprefix("video.") for name in io.CAMERAS]
        if (list(env.camera_names) != cameras or list(wrapper.camera_names) != cameras
                or not all(int(x) == 256 for x in env.camera_heights)
                or not all(int(x) == 256 for x in env.camera_widths)
                or any(env.camera_depths) or not wrapper.enable_render
                or not env.use_camera_obs or not env.has_offscreen_renderer):
            raise ValueError("Native three-camera RGB rendering contract differs")
        if env.obj_instance_split != self.split:
            raise ValueError("Native object instance split differs")
        pairs = {(int(left), int(right)) for left, right in env.layout_and_style_ids}
        allowed = ({(i, i) for i in range(1, 11)} if self.split == "target"
                   else {(i, j) for i in range(11, 61) for j in range(11, 61)})
        expected = {(left, right) for left, right in allowed
                    if left not in env.EXCLUDE_LAYOUTS and right not in env.EXCLUDE_STYLES}
        if not pairs or pairs != expected or (int(env.layout_id), int(env.style_id)) not in pairs:
            raise ValueError("Native scene split differs from official layout/style selection")
        return {"robot": "PandaOmron", "controller": type(controller).__name__,
                "action_split_indexes": parts, "action_dim": 12,
                "layout_style_pairs_sha256": _digest(sorted(pairs)),
                "layout_style_pair_count": len(pairs), "ignore_done": True,
                "boundary_horizon_truncation": True}

    def _rng_snapshot(self, *, include_env=True):
        import numpy as np
        state = np.random.get_state()
        result = {"numpy_global": {"algorithm": state[0], "keys": state[1].tolist(),
                                   "position": int(state[2]), "has_gauss": int(state[3]),
                                   "cached_gaussian": float(state[4])}}
        if include_env:
            result["env_rng"] = safe_json(self._native.rng.bit_generator.state)
        return result

    def _error(self, stage, exc):
        self._faulted = True
        timestep = getattr(self._native, "timestep", None) if self._env is not None else None
        return NativeBoundaryError(stage, exc, seed=self.seed, steps=self.steps, native_timestep=timestep)

    def reset(self, seed=None):
        self._guard()
        if seed is not None:
            self._seed(seed)
            self.seed = seed
            import numpy as np
            np.random.seed(seed)
        self.steps, self._last_observation = 0, None
        try:
            before = self._rng_snapshot()
            with private_object_xml(self._source):
                raw, info = self._env.reset(seed=seed)
            self.reset_count += 1
            io.observation(raw)
            if self._qualify() != self._identity["native_contract"]:
                raise ValueError("Native contract changed at reset")
            if self._native.timestep != 0:
                raise ValueError("Episode must begin before its first control action")
            self._last_observation = deepcopy(raw)
            self._ended = False
            evidence = self.snapshot()
            evidence.update(rng_before_reset=before, reset_seed_argument=seed,
                            info=safe_json(info), initial_observation=io.summary(io.observation(raw)))
            return deepcopy(raw), evidence
        except Exception as exc:
            raise self._error("reset", exc) from exc

    def observation(self):
        self._guard()
        if self._last_observation is None:
            raise RuntimeError("Reset a native episode before observing")
        return deepcopy(self._last_observation)

    def _rerender_state(self, mujoco):
        """Read guards only; never refresh sensors, controllers or simulation."""
        import numpy as np
        env, sim = self._native, self._native.sim
        spec = mujoco.mjtState.mjSTATE_INTEGRATION
        integration = np.empty(mujoco.mj_stateSize(sim.model._model, spec), dtype=np.float64)
        mujoco.mj_getState(sim.model._model, sim.data._data, integration, spec)
        physical = np.asarray(sim.get_state().flatten(), dtype="<f8")
        if not np.isfinite(integration).all() or not np.isfinite(physical).all():
            raise ValueError("Non-finite simulator state during RGB readback")
        controllers = []
        for robot in env.robots:
            composite = robot.composite_controller
            for name, controller in [("composite", composite), *composite.part_controllers.items()]:
                fields = {}
                for key, value in vars(controller).items():
                    if key.startswith("interpolator"):
                        fields[key] = None if value is None else {"id": id(value), "state": safe_json(vars(value))}
                    elif key.startswith(("goal", "_goal")) or key in {"_applied_action_dict", "ori_ref", "relative_ori"}:
                        fields[key] = safe_json(value)
                controllers.append({"part": name, "id": id(controller), "fields": fields})
        counters = {"steps": self.steps, "reset_count": self.reset_count, "seed": self.seed,
                    "ended": self._ended, "native": {key: getattr(env, key) for key in
                    ("timestep", "cur_time", "done", "model_timestep", "control_timestep")}}
        return {"integration": integration.tobytes(), "physical": physical.tobytes(),
                "simulation_time": float(sim.data.time), "rng": _digest(self._rng_snapshot()),
                "counters": _digest(counters), "controllers": _digest(controllers),
                "cached_observation": _digest(io.summary(io.observation(self._last_observation)))}

    def rerender_observation(self):
        """Redraw RGB in place for strict replay comparison, including at horizon.

        The pinned MjSim.render path calls only the existing context's render and
        read_pixels methods. Its scene/readback calls never run controllers or
        advance physics; independent before/after guards also check failures.
        """
        self._guard()
        if self._last_observation is None:
            raise RuntimeError("Reset a native episode before redrawing RGB")
        try:
            # These modules must already belong to the constructed native owner.
            # Readback must not import an engine or create a rendering context.
            mujoco = sys.modules["mujoco"]
            macros = sys.modules["robosuite.macros"]
            mapping = sys.modules["robosuite.utils.mjcf_utils"].IMAGE_CONVENTION_MAPPING
            convention = mapping[macros.IMAGE_CONVENTION]
            if type(convention) is not int or convention not in (-1, 1):
                raise ValueError("Unsupported native image convention")
            env, sim = self._native, self._native.sim
            context = sim._render_context_offscreen
            if context is None:
                raise RuntimeError("RGB readback requires the existing offscreen context")
            gl_context, render_context = context.gl_ctx, context.con
            gl_handle = getattr(gl_context, "_context", None)
            if not gl_handle or render_context is None or render_context.offWidth < 256 or render_context.offHeight < 256:
                raise RuntimeError("RGB readback cannot create or resize a rendering context")
            model, data = sim.model, sim.data
            before = self._rerender_state(mujoco)
            raw = deepcopy(self._last_observation)
            for name in io.CAMERAS:
                try:
                    pixels = sim.render(camera_name=name.removeprefix("video."), width=256, height=256, depth=False)
                finally:
                    # Inspect even when rendering raises; never restore mutated
                    # state or mask an unsafe readback as a reusable observation.
                    after = self._rerender_state(mujoco)
                    if (self._native is not env or env.sim is not sim or sim.model is not model or sim.data is not data
                            or sim._render_context_offscreen is not context
                            or context.gl_ctx is not gl_context or gl_context._context is not gl_handle
                            or context.con is not render_context):
                        raise RuntimeError("Native context changed during RGB readback")
                    if after != before:
                        raise RuntimeError("Native state changed during RGB readback")
                # Same order as RobotEnv.camera_rgb and Gym.get_basic_observation.
                raw[name] = pixels[::convention][::-1, :, :].copy()
            io.observation(raw)
            return raw
        except Exception as exc:
            raise self._error("rerender", exc) from exc

    def snapshot(self):
        self._guard()
        if self._last_observation is None:
            raise RuntimeError("Reset a native episode before capturing evidence")
        import numpy as np
        env = self._native
        xml = env.sim.model.get_xml()
        if not isinstance(xml, str) or not xml:
            raise ValueError("Native model XML missing")
        state = np.asarray(env.sim.get_state().flatten(), dtype="<f8")
        if state.ndim != 1 or not state.size or not np.isfinite(state).all():
            raise ValueError("Native flattened simulator state invalid")
        meta, rng = safe_json(env.get_ep_meta()), self._rng_snapshot()
        return {"schema": "robocasa-episode-boundary.v1", "identity_sha256": self.identity_sha256,
                "seed": self.seed, "reset_count": self.reset_count, "constructor_reset_count": 1,
                "initialize_numpy": self.initialize_numpy,
                "constructor_rng_before": deepcopy(self.constructor_rng_before),
                "constructor_rng_after_initialization": deepcopy(self.constructor_rng_after_initialization),
                "episode_reset_count": self.reset_count - 1, "steps": self.steps,
                "native_timestep": int(env.timestep), "simulation_time": float(env.sim.data.time),
                "ep_meta": meta, "ep_meta_sha256": _digest(meta),
                "xml": xml, "xml_sha256": hashlib.sha256(xml.encode()).hexdigest(),
                "sim_state": state.tolist(), "sim_state_dtype": "float64_le",
                "sim_state_sha256": hashlib.sha256(state.tobytes()).hexdigest(),
                "rng": rng, "rng_sha256": _digest(rng),
                "restore_scope": "Episode-boundary reconstruction/replay evidence only; no arbitrary mid-rollout restore"}

    def step(self, value):
        self._guard()
        if self._last_observation is None or self._ended:
            raise RuntimeError("Reset an active native episode before stepping")
        mapped = io.gym_action(value)
        before = int(self._native.timestep)
        try:
            raw, reward, terminated, truncated, info = self._env.step(mapped)
            self.steps += 1
            io.observation(raw)
            if not math.isfinite(float(reward)):
                raise ValueError("Non-finite native reward")
            if int(self._native.timestep) != before + 1:
                raise ValueError("Native step did not advance exactly one control cycle")
            self._last_observation = deepcopy(raw)
            truncated = bool(truncated or self.steps >= self._identity["horizon"])
            self._ended = bool(terminated or truncated)
            # Reconstruction compares every returned physical state and RNG,
            # without serializing the unchanged model XML at every action.
            import numpy as np
            state = np.asarray(self._native.sim.get_state().flatten(), dtype="<f8")
            if state.ndim != 1 or not state.size or not np.isfinite(state).all():
                raise ValueError("Invalid native state after action")
            return {"observation": deepcopy(raw), "reward": float(reward),
                    "success": bool(info["success"]), "terminated": bool(terminated),
                    "truncated": truncated, "steps": self.steps,
                    "native_timestep": int(self._native.timestep), "action_dim": 12,
                    "simulation_time": float(self._native.sim.data.time), "info": safe_json(info),
                    "sim_state_sha256": hashlib.sha256(state.tobytes()).hexdigest(),
                    "rng_sha256": _digest(self._rng_snapshot())}
        except Exception as exc:
            raise self._error("step", exc) from exc

    def _dispose(self):
        global _POISONED
        env, self._env = self._env, None
        if env is None:
            return None
        try:
            native = env.unwrapped.env
            env.close()
            if native.sim is not None or getattr(native, "viewer", None) is not None:
                raise RuntimeError("Native simulator/viewer retained after close")
            return None
        except Exception as exc:
            _POISONED = True
            return f"{type(exc).__name__}: {exc}"

    def close(self):
        global _ACTIVE
        if self._closed:
            return {"closed": True, "process_exit_required": _POISONED}
        self._guard(allow_fault=True)
        error = self._dispose()
        self._closed = True
        self._last_observation = None
        if _ACTIVE is not None and _ACTIVE() is self:
            _ACTIVE = None
        if error:
            raise NativeBoundaryError("close", RuntimeError(error), seed=self.seed,
                                      steps=self.steps, cleanup_error=error)
        return {"closed": True, "native_sim_released": True, "native_viewer_released": True}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
