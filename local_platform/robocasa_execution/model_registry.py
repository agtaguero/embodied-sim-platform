"""Fresh, leased RoboCasa pi0.5 qualification; status reads never load a model.

Settings under robocasa_execution select binding_path, model_python,
native_python, native_source and a 30..3600 second validation_timeout. READY
means a real 50x12 checkpoint forward on a fresh native three-camera/state16
observation. It never establishes native policy control or a benchmark score.
Queue, cancellation, hard subprocess budgets and lease cleanup reuse the
established model-registry lifecycle without changing RoboTwin qualification.
"""
from __future__ import annotations

from local_platform.persistence.business_queue import notify_submission
from local_platform.qualification_requests import local_qualification_request
from local_platform.native.source_identity import execution_sources
import argparse
import json
import stat
import numpy as np
import os
from pathlib import Path
from local_platform.installation_paths import NATIVE_BINDING_PATHS, installation_fields, installation_path
import time
import uuid

from . import io, policy
from .artifacts import EpisodeArtifacts, _encode, _object
from .native import renderer_environment
from ..evaluation_protocols import get_protocol
from local_platform.models.native_registry import NativeModelRegistry
from local_platform.native.qualification_inputs import http_error as _http, snapshot as _snapshot, sha256 as _sha
from local_platform.native.runtime_identity import runtime_identity as _runtime_identity
from local_platform.native.serde import now, digest

from local_platform.benchmarks.context import training_provenance

ROOT = Path(__file__).resolve().parents[2]
ALGORITHM, PROFILE = "pi05-libero", io.PROFILE
PATH_FIELDS = ("binding_path", "model_python", "native_python", "native_source")
TASK, SPLIT, SEED = "CloseToasterOvenDoor", "pretrain", 7
MAX_JSON = 16 * 1024**2
ENVIRONMENT = ("MUJOCO_GL", "PYOPENGL_PLATFORM", "CUDA_VISIBLE_DEVICES", "MUJOCO_EGL_DEVICE_ID",
               "__EGL_VENDOR_LIBRARY_FILENAMES", "LIBGL_ALWAYS_SOFTWARE", "PATH", "LD_LIBRARY_PATH",
               "LD_PRELOAD", "PYTHONHOME", "CONDA_PREFIX", "VIRTUAL_ENV")
RENDERER_ENVIRONMENT = ENVIRONMENT[:6]


def _path(value, *, directory=False):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("An explicit canonical local path is required")
    path = Path(value)
    if (not path.is_absolute() or str(path) != value or path.resolve(strict=True) != path
            or any(item.is_symlink() for item in (path, *path.parents))):
        raise ValueError("Paths must be canonical and cannot traverse symlinks")
    mode = path.stat().st_mode
    if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
        raise ValueError("An existing directory is required" if directory else "An existing ordinary file is required")
    return path


def _python(value):
    # Preserve the venv's argv path/sys.prefix. Only the final interpreter
    # component may be a symlink; the resolved binary is frozen by SHA256.
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("An explicit local Python interpreter is required")
    path = Path(value)
    if (not path.is_absolute() or str(path) != value or path.parent.resolve(strict=True) != path.parent
            or any(parent.is_symlink() for parent in path.parents)):
        raise ValueError("Python interpreter parent must be canonical")
    binary = path.resolve(strict=True)
    if not stat.S_ISREG(binary.stat().st_mode) or not os.access(binary, os.X_OK):
        raise ValueError("Python must resolve to an ordinary executable binary")
    return path


def _read(path, limit):
    with _path(str(path)).open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Qualification document exceeds its size budget")
    value = json.loads(data, object_pairs_hook=_object,
                       parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"Nonfinite JSON: {value}")))
    _encode(value, limit)
    return value


def owns_model(model):
    return model.get("algorithm") == ALGORITHM and model.get("execution_profile") == PROFILE


def bounded_json(path, maximum=MAX_JSON):
    return _read(path, maximum)


def atomic_json(path, value):
    """Durable creation only: qualification evidence is never overwritten."""
    path = Path(path)
    return EpisodeArtifacts(path.parent).write_json(path.name, value)


def _environment():
    values = {key: os.environ.get(key) for key in ENVIRONMENT}
    if values["MUJOCO_GL"] is None:
        values["MUJOCO_GL"] = "egl"
    return {**values, "PYTHONPATH": str(ROOT), "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
            "XLA_PYTHON_CLIENT_PREALLOCATE": "false", "PYTHONDONTWRITEBYTECODE": "1"}


def platform_sources():
    """Bind model qualification entry points and their actual local import closure."""
    return execution_sources([
        'local_platform/robocasa_execution/model_registry.py',
        'local_platform/robocasa_execution/policy.py',
    ])


def _input_paths(binding, config, runtimes):
    """Metadata inventory, never a full weight hash on a status read.

    Native assets are represented by the captured XML/state boundary, not by a
    claim to hash the entire installed asset collection. Native Python/config
    additions are included; model/source trees include every installed file.
    """
    paths = set()

    def add(values):
        for path in values:
            paths.add(str(path))
            if len(paths) > 20000:
                raise ValueError("Qualification input inventory exceeds its file budget")

    add([config[key] for key in PATH_FIELDS if key != "native_source"] + [binding["tokenizer_path"]])
    for name in ("source_root", "model_root"):
        root = _path(binding[name], directory=True)
        add(path for path in root.rglob("*") if path.is_file())
    source = Path(config["native_source"])
    for root, package in ((source, "robocasa"), (source.parent / "robocasa-robosuite-source", "robosuite")):
        for folder, directories, files in os.walk(root / package):
            directories[:] = sorted(name for name in directories if name not in {"assets", "__pycache__"})
            add(Path(folder) / name for name in files if Path(name).suffix in {".py", ".json", ".yaml", ".yml"})
        git = root / ".git"
        if git.is_file():
            add([git])
            line = git.read_text().strip()
            if not line.startswith("gitdir: "):
                raise ValueError("Invalid native source Git metadata")
            git = (root / line[8:]).resolve()
        if git.is_dir():
            common = (git / (git / "commondir").read_text().strip()).resolve() if (git / "commondir").is_file() else git
            add(path for path in (git / "HEAD", git / "commondir", common / "packed-refs") if path.is_file())
            if (git / "HEAD").is_file():
                head = (git / "HEAD").read_text().strip()
                if head.startswith("ref: ") and (common / head[5:]).is_file():
                    add([common / head[5:]])
    add(ROOT / name for name in platform_sources())
    add(policy.SPECIFICATION.glob("*.json"))
    add([ROOT / "config/runtime-specs/robocasa/requirements.txt",
         ROOT / "config/runtime-specs/robocasa/reference-requirements.txt",
         ROOT / "config/evaluation-protocols/robocasa-target50-pretrain.v2.json"])
    sites = set()
    for key in ("model_python", "native_python"):
        prefix = Path(config[key]).parent.parent
        add(path for path in (prefix / "pyvenv.cfg",) if path.is_file())
        sites.update(prefix.glob("lib/python*/site-packages"))
    for runtime in runtimes.values():
        add(runtime["metadata_files"])
        sites.update(Path(path).parent.parent for path in runtime["metadata_files"])
        # Detect newly installed distributions using metadata only; never spawn
        # a Python interpreter or import its packages on a qualification read.
        for site in {Path(path).parent.parent for path in runtime["metadata_files"]}:
            for info in site.iterdir():
                if info.name.endswith((".dist-info", ".egg-info")) and info.is_dir():
                    add(info / name for name in ("METADATA", "RECORD", "direct_url.json") if (info / name).is_file())
    # A dedicated overlay may reuse a read-only base package directory. Changes
    # to its Python search path must invalidate READY even at identical versions.
    for site in sites:
        add(site.glob("*.pth"))
    return sorted(paths)


def verify_binding_identity(binding, config, interpreter_sha):
    if (not isinstance(binding, dict) or binding.get("schema") != "robocasa-pi05-binding.v1"
            or binding.get("profile") != PROFILE or binding.get("source_revision") != policy.SOURCE_REVISION
            or binding.get("checkpoint_revision") != policy.CHECKPOINT_REVISION
            or binding.get("config") != policy.MODEL_CONFIG or binding.get("use_quantile_norm") is not False
            or binding.get("python") != config["model_python"]
            or binding.get("python_executable_sha256") != interpreter_sha):
        raise ValueError("An exact frozen RoboCasa pi0.5 source/checkpoint/config/Python binding is required")


def _binding(binding, config):
    verify_binding_identity(binding, config, _sha(_python(config["model_python"]).resolve()))
    for key in ("source_root", "model_root"):
        _path(binding.get(key), directory=True)
    _path(binding.get("tokenizer_path"))


def _verify_forward(report, binding, observation):
    identity = policy.binding_identity(binding)
    metadata, forward = report.get("metadata", {}), report.get("forward", {})
    if (report.get("schema") != "robocasa-pi05-forward.v1" or report.get("identity_sha256") != identity
            or report.get("shape") != [50, 12] or report.get("finite") is not True
            or report.get("model_ready") is not False or report.get("native_control_verified") is not False
            or metadata.get("profile") != PROFILE or metadata.get("identity_sha256") != identity
            or metadata.get("prediction_horizon") != 50 or metadata.get("execution_horizon") != 5
            or metadata.get("action_width") != 12 or metadata.get("action_dtype") != "float64"
            or metadata.get("real_model") is not True
            or metadata.get("model_ready") is not False or metadata.get("synthetic_worker")
            or metadata.get("source_revision") != binding["source_revision"]
            or metadata.get("checkpoint_revision") != binding["checkpoint_revision"]
            or metadata.get("runtime_packages") != binding["runtime_packages"]
            or metadata.get("python_version") != binding["python_version"]
            or metadata.get("config") != binding["config"] or metadata.get("normalization") != "mean_std_32d"
            or metadata.get("rng_semantics") != "initial_key_0; infer_split_once; episode_reset_does_not_reseed"
            or forward.get("identity_sha256") != identity or type(forward.get("index")) is not int
            or forward["index"] != 1 or forward.get("real_model_forward") is not True
            or forward.get("observation_sha256") != observation["observation_sha256"]):
        raise ValueError("Real RoboCasa forward differs from the frozen model/input identity")
    actions = policy._chunk(report["actions"])
    if not np.isfinite(actions).all():
        raise ValueError("Qualification forward requires a fully finite action chunk")
    if forward.get("actions_sha256") != policy._digest(actions.astype("<f8").tobytes()):
        raise ValueError("Forward action digest mismatch")
    for key in ("rng_before", "rng_after"):
        policy._transport.validate_rng(forward[key])
    if forward["rng_before"]["key_data"] != [0, 0] or forward["rng_after"] == forward["rng_before"]:
        raise ValueError("Fresh forward must advance the official initial RNG")


def _verify_native(native, observation, config, runtime, observation_path):
    identity, initial = native.get("identity", {}), native.get("initial", {})
    decoded = policy.decode_observation(observation)
    packages = {key.lower().replace("_", "-"): value for key, value in identity.get("installed_distributions", {}).items()}
    horizon = next(item["max_steps"] for item in get_protocol("robocasa-target50-pretrain.v2")["configurations"]
                   if item["task_id"] == TASK)
    if (native.get("schema") != "robocasa-native-qualification-input.v1"
            or native.get("task_id") != TASK or native.get("split") != SPLIT
            or type(native.get("seed")) is not int or native["seed"] != SEED
            or type(native.get("slot_index")) is not int or native["slot_index"] != 0
            or native.get("real_native_observation") is not True or native.get("cleanup_complete") is not True
            or native.get("observation_sha256") != observation["observation_sha256"]
            or native.get("observation_file_sha256") != _sha(observation_path)
            or identity.get("schema") != "robocasa-native-identity.v1" or identity.get("profile") != PROFILE
            or identity.get("task_id") != TASK or identity.get("split") != SPLIT
            or type(identity.get("horizon")) is not int or identity["horizon"] != horizon
            or identity.get("action_dim") != 12 or identity.get("state_dim") != 16
            or identity.get("camera_names") != list(io.CAMERAS)
            or identity.get("native_contract", {}).get("robot") != "PandaOmron"
            or identity.get("native_contract", {}).get("controller") != "HybridMobileBase"
            or identity.get("native_contract", {}).get("action_dim") != 12
            or identity.get("source", {}).get("path") != config["native_source"]
            or identity.get("python") != config["native_python"]
            or identity.get("python_version") != runtime["python_version"]
            or identity.get("python_executable_sha256") != runtime["executable_sha256"]
            or packages != runtime["versions"]
            or identity.get("renderer_environment") != renderer_environment(_environment())
            or identity.get("platform_source_sha256") != {name: _sha(Path(__file__).with_name(name))
                                                           for name in ("native.py", "io.py")}
            or initial.get("schema") != "robocasa-episode-boundary.v1"
            or initial.get("identity_sha256") != digest(identity)
            or any(type(initial.get(key)) is not int or initial[key] != expected for key, expected in
                   {"seed": SEED, "reset_count": 2, "constructor_reset_count": 1, "episode_reset_count": 1,
                    "steps": 0, "native_timestep": 0}.items())
            or initial.get("initialize_numpy") is not True or "reset_seed_argument" not in initial
            or initial["reset_seed_argument"] is not None
            or any(not isinstance(initial.get(key), dict) or not initial[key] for key in
                   ("constructor_rng_before", "constructor_rng_after_initialization", "rng_before_reset"))
            or initial.get("initial_observation") != io.summary(decoded)):
        raise ValueError("Fresh native observation/reset provenance mismatch")
    if (not isinstance(initial.get("xml"), str) or not initial["xml"]
            or initial.get("xml_sha256") != policy._digest(initial["xml"].encode())
            or initial.get("ep_meta_sha256") != digest(initial.get("ep_meta"))
            or initial.get("rng_sha256") != digest(initial.get("rng"))):
        raise ValueError("Native boundary XML/metadata/RNG digest mismatch")
    state = policy.np.asarray(initial.get("sim_state"), dtype="<f8")
    if (state.ndim != 1 or not state.size or not policy.np.isfinite(state).all()
            or initial.get("sim_state_dtype") != "float64_le"
            or initial.get("sim_state_sha256") != policy._digest(state.tobytes())):
        raise ValueError("Native boundary physical state digest mismatch")


class RoboCasaModelRegistry(NativeModelRegistry):
    supervisor_pid_env = policy.QUALIFICATION_PARENT_ENV
    qualification_name = "RoboCasa"
    """RoboCasa-specific proofs with the shared leased queue/cancellation lifecycle."""

    owns = staticmethod(owns_model)

    def _folder(self, identifier):
        if (not isinstance(identifier, str) or len(identifier) != 16
                or any(char not in "0123456789abcdef" for char in identifier)):
            raise _http(404, "未知 RoboCasa 模型资格")
        return self.models.directory / "models" / identifier

    def _config(self):
        config = dict(self.manager.config().get("robocasa_execution", {}))
        config.update(self.overrides)
        if not config.get("native_source"):
            runtime = self.manager.config().get("runtimes", {}).get("robocasa", {})
            config["native_source"] = runtime.get("source_path") or runtime.get("source")
        result = {}
        for key in PATH_FIELDS:
            value = config.get(key)
            if not value:
                raise ValueError(f"RoboCasa {key} requires a server path")
            value = installation_path(value, ROOT)
            path = Path(value)
            if path.parent.resolve() != path.parent or str(path) != str(value):
                raise ValueError(f"RoboCasa {key} parent must be canonical")
            result[key] = str(path)
        timeout = config.get("validation_timeout", 1800)
        if type(timeout) is not int or not 30 <= timeout <= 3600:
            raise ValueError("RoboCasa validation_timeout must be an integer in [30,3600]")
        return {**result, "validation_timeout": timeout}

    def _owned(self, identifier):
        self._folder(identifier)
        model = self.models._get("models", identifier)
        if not self.owns(model):
            raise _http(409, "此模型不属于 RoboCasa PandaOmron 资格登记")
        return model

    def catalog(self):
        registered = [model for model in self.models.list() if self.owns(model)]
        if registered:
            return self.model(registered[0]["id"])
        row = {"id": None, "name": "Official RoboCasa Pi0.5 PandaOmron", "algorithm": ALGORITHM,
               "model_kind": "vision_language_action", "execution_profile": PROFILE, "benchmark_id": "robocasa",
               "status": "BLOCKED", "model_ready": False, "native_control_verified": False,
               "error": "尚未执行真实原生输入与模型前向资格验证"}
        try:
            if not Path(self._config()["binding_path"]).is_file():
                row.update(status="NOT_INSTALLED", error="官方 RoboCasa checkpoint 的冻结绑定尚未安装")
        except (OSError, ValueError, TypeError) as exc:
            row["error"] = str(exc)
        return dict(row, training_provenance=training_provenance("robocasa"))

    def submit(self, name=None, *, _identifier=None, idempotency_key=None):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            return cluster.model_qualifications.submit(self, 'robocasa', name=name, idempotency_key=idempotency_key)
        if name is not None and (not isinstance(name, str) or not 1 <= len(name) <= 120):
            raise _http(422, "模型名称需要 1–120 字符")
        if self.stop.is_set():
            raise _http(409, "资格服务正在停止")
        with local_qualification_request(self.models, "robocasa", idempotency_key, name) as (previous, remember):
            if previous is not None:
                return previous
            for old in self.models.list():
                if self.owns(old) and old["status"] == "VALIDATING":
                    return remember(old)
            identifier = _identifier or uuid.uuid4().hex[:16]
            folder = self._folder(identifier)
            folder.mkdir(parents=True)
            model = {"id": identifier, "name": name or "Official RoboCasa Pi0.5 PandaOmron", "created_at": now(),
                     "model_kind": "vision_language_action", "algorithm": ALGORITHM, "execution_profile": PROFILE,
                     "io_profile_id": PROFILE, "benchmark_id": "robocasa", "status": "VALIDATING",
                     "validation_stage": "queued", "model_ready": False, "native_control_verified": False,
                     "error": None, "validation": None, "manifest_path": None, "manifest_sha256": None,
                     "weights_sha256": None, "training": training_provenance("robocasa")}
            try:
                config = self._config()
                _path(config["native_source"], directory=True)
                for key in ("native_python", "model_python"):
                    _python(config[key])
                binding = bounded_json(config["binding_path"])
                binding = installation_fields(binding, NATIVE_BINDING_PATHS, ROOT)
                _binding(binding, config)
                frozen = folder / "robocasa-binding.json"
                atomic_json(frozen, binding)
                request = {"schema": "robocasa-qualification-request.v1", "model_id": identifier,
                           "config": config, "environment": _environment(), "binding_sha256": _sha(frozen),
                           "source_binding_sha256": _sha(config["binding_path"]),
                           "identity_sha256": policy.binding_identity(binding)}
                atomic_json(folder / "robocasa-request.json", request)
                model.update(binding_path=str(frozen), identity_sha256=request["identity_sha256"],
                             manifest_path=str(folder / "robocasa-request.json"), manifest_sha256=digest(request),
                             weights_sha256=binding.get("checkpoint_manifest_sha256"), request_sha256=digest(request))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                model.update(status="BLOCKED", validation_stage="installation", error=str(exc), finished_at=now())
            self.models._save("models", remember(model))
            if model["status"] == "VALIDATING":
                notify_submission(self.queue, identifier, self.compute_lock)
            return model

    def _request(self, model):
        folder = self._folder(model["id"])
        request = bounded_json(folder / "robocasa-request.json")
        if (digest(request) != model["request_sha256"] or request["config"] != self._config()
                or request["environment"] != _environment()):
            raise ValueError("Server configuration/environment or qualification request changed")
        if (_sha(folder / "robocasa-binding.json") != request["binding_sha256"]
                or _sha(request["config"]["binding_path"]) != request["source_binding_sha256"]):
            raise ValueError("Frozen model binding changed")
        return request

    def model(self, identifier, require_ready=False):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            return cluster.model_qualifications.model(self, identifier, 'robocasa', require_ready=require_ready)
        model = self._owned(identifier)
        if model["status"] == "READY":
            try:
                request = self._request(model)
                folder = self._folder(identifier)
                proof = bounded_json(folder / "robocasa-qualification.json")
                if (digest(proof) != model["qualification_sha256"] or proof.get("schema") != "robocasa-model-qualification.v1"
                        or proof.get("identity_sha256") != model["identity_sha256"] or proof.get("execution_profile") != PROFILE):
                    raise ValueError("Frozen qualification record changed")
                for path, expected in proof["evidence_sha256"].items():
                    if _sha(_path(path)) != expected:
                        raise ValueError("Frozen forward/native evidence changed")
                binding = bounded_json(folder / "robocasa-binding.json")
                paths = _input_paths(binding, request["config"], proof["runtimes"])
                if _snapshot(paths) != proof["input_snapshot"]:
                    raise ValueError("Installed model/source/runtime inputs changed; requalification is required")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                model = dict(model, status="BLOCKED", model_ready=False, qualified_status="READY", error=str(exc))
        if require_ready and model["status"] != "READY":
            raise _http(409, model.get("error") or "RoboCasa 模型尚未取得真实前向资格")
        return dict(model, training_provenance=training_provenance("robocasa"))

    def binding(self, identifier):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            profile = cluster.executor.resolve_profile('robocasa_model_validation', 'service.model_qualification')
            proof = cluster.model_qualifications.binding(identifier, profile)
            return {**proof['binding'], 'qualification_sha256': proof['qualification_sha256']}
        model = self.model(identifier, require_ready=True)
        config = self._request(model)["config"]
        return {"model_id": model["id"], "model_name": model["name"], "identity_sha256": model["identity_sha256"],
                "binding_path": model["binding_path"], "binding": bounded_json(model["binding_path"]),
                "qualification_sha256": model["qualification_sha256"],
                **{key: config[key] for key in ("native_python", "model_python", "native_source")}}

    def execute(self, identifier):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            return cluster.model_qualifications.execute(self, identifier, 'robocasa')
        from local_platform.native.leases import reap_execution as _reap_execution
        model = self._owned(identifier)
        if model["status"] != "VALIDATING":
            return model
        cancelled = lambda: self.stop.is_set() or self._owned(identifier)["status"] != "VALIDATING"
        try:
            lease = self.compute_lock.claim("robocasa_model_validation", identifier, mode="gpu", cancel=cancelled,
                                            workload="execution")
        except Exception as exc:
            self._update(identifier, status="BLOCKED", validation_stage="failed", error=str(exc))
            raise
        if lease is None:
            return None
        outcome = "failed"
        try:
            lease.assert_current()
            request = self._request(model)
            config, folder = request["config"], self._folder(identifier)
            deadline = time.monotonic() + config["validation_timeout"]
            binding = bounded_json(folder / "robocasa-binding.json")
            runtimes = {}
            for key in ("model", "native"):
                runtimes[key] = _runtime_identity(config[key + "_python"])
                if time.monotonic() >= deadline:
                    raise RuntimeError("Qualification exceeded its wall-clock budget")
            _binding(binding, config)
            if (runtimes["model"]["python_version"] != binding["python_version"]
                    or runtimes["model"]["python"] != config["model_python"]
                    or runtimes["model"]["executable_sha256"] != binding["python_executable_sha256"]
                    or {key: runtimes["model"]["versions"].get(key.lower().replace("_", "-")) for key in policy.RUNTIME_PACKAGES}
                    != binding["runtime_packages"]):
                raise ValueError("Installed model runtime differs from its frozen binding")
            paths = _input_paths(binding, config, runtimes)
            before = _snapshot(paths)
            with (folder / "robocasa-validation.log").open("x") as log:
                verify = [config["model_python"], "-u", "-m", "local_platform.robocasa_execution.policy",
                          "validate-binding", "--binding", str(folder / "robocasa-binding.json"),
                          "--parent-pid", "supervisor"]
                self._update(identifier, lease, validation_stage="installation_identity")
                self._run(identifier, verify, lease, deadline, cancelled, log)
                self._update(identifier, lease, validation_stage="native_observation")
                self._run(identifier, [config["native_python"], "-u", "-m", "local_platform.robocasa_execution.model_registry",
                    "capture", "--source", config["native_source"], "--output", str(folder / "robocasa-observation.json"),
                    "--report", str(folder / "robocasa-native.json"), "--parent-pid", "supervisor"],
                    lease, deadline, cancelled, log)
                native, observation = (bounded_json(folder / f"robocasa-{name}.json") for name in ("native", "observation"))
                _verify_native(native, observation, config, runtimes["native"], folder / "robocasa-observation.json")
                self._update(identifier, lease, validation_stage="checkpoint_forward")
                self._run(identifier, [config["model_python"], "-u", "-m", "local_platform.robocasa_execution.policy",
                    "forward", "--binding", str(folder / "robocasa-binding.json"), "--observation",
                    str(folder / "robocasa-observation.json"), "--report", str(folder / "robocasa-forward.json"),
                    "--parent-pid", "supervisor"], lease, deadline, cancelled, log)
                self._run(identifier, verify, lease, deadline, cancelled, log)
            report = bounded_json(folder / "robocasa-forward.json")
            _verify_forward(report, binding, observation)
            self._request(model)
            for key in ("model", "native"):
                if _runtime_identity(config[key + "_python"]) != runtimes[key]:
                    raise ValueError("Runtime identity changed during qualification")
                if time.monotonic() >= deadline:
                    raise RuntimeError("Qualification exceeded its wall-clock budget")
            if _snapshot(_input_paths(binding, config, runtimes)) != before:
                raise ValueError("Model/source/runtime inputs changed during qualification")
            evidence = {}
            for name in ("request", "binding", "observation", "native", "forward"):
                path = folder / f"robocasa-{name}.json"
                with path.open("rb") as stream:
                    os.fsync(stream.fileno())
                evidence[str(path)] = _sha(path)
            proof = {"schema": "robocasa-model-qualification.v1", "model_id": identifier,
                     "identity_sha256": request["identity_sha256"], "execution_profile": PROFILE,
                     "runtimes": runtimes, "input_snapshot": before, "evidence_sha256": evidence,
                     "qualified_at": now(), "real_model_forward": True, "native_control_verified": False,
                     "benchmark_score": None, "qualification_case": {"task_id": TASK, "split": SPLIT, "seed": SEED, "slot_index": 0},
                     "scope": "fresh native three-camera/state16 input and 50x12 checkpoint forward; execute-five contract only",
                     "native_asset_scope": "captured episode XML/state; native package source/config inventory, not all asset bytes"}
            lease.assert_current()
            atomic_json(folder / "robocasa-qualification.json", proof)
            model = self._update(identifier, lease, status="READY", model_ready=True, validation_stage="complete",
                finished_at=now(), qualification_path=str(folder / "robocasa-qualification.json"),
                qualification_sha256=digest(proof), validation=report)
            outcome = "completed" if model["status"] == "READY" else "cancelled"
            return model
        except Exception as exc:
            self._update(identifier, lease, status="BLOCKED", model_ready=False,
                         validation_stage="failed", error=str(exc)[-3000:], finished_at=now())
            raise
        finally:
            with self.models.lock:
                process = self.processes.get(identifier)
            _reap_execution(self.models, self.processes, self._pending_execution_cleanup,
                            identifier, process, lease, outcome)


def _capture(source, output, report):
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('egl')
    from .native import NativeRoboCasa
    source = _path(str(source), directory=True)
    output, report = Path(output), Path(report)
    if output.exists() or report.exists() or output.parent != report.parent:
        raise ValueError("Fresh native qualification output paths in one owned directory are required")
    _path(str(output.parent), directory=True)
    native = NativeRoboCasa(source, TASK, SPLIT, seed=SEED, initialize_numpy=True)
    try:
        raw, initial = native.reset()
        observation = policy.encode_observation(io.observation(raw))
        identity = native.identity
    finally:
        native.close()  # Any cleanup failure prevents publication and READY.
    atomic_json(output, observation)
    atomic_json(report, {"schema": "robocasa-native-qualification-input.v1", "task_id": TASK, "split": SPLIT,
                        "seed": SEED, "slot_index": 0, "real_native_observation": True, "cleanup_complete": True,
                        "identity": identity, "initial": initial, "observation_sha256": observation["observation_sha256"],
                        "observation_file_sha256": _sha(output)})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("capture",))
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--parent-pid", required=True, type=policy.parent_pid_argument)
    args = parser.parse_args(argv)
    policy._transport.bind_parent_lifetime(args.parent_pid)
    _capture(args.source, args.output, args.report)


if __name__ == "__main__":
    main()
