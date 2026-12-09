"""Explicit, leased RoboTwin model qualification; status reads never load ML.

Server settings live under ``robotwin_execution`` and contain absolute paths
``binding_path``, ``model_python``, ``native_python`` and ``native_source``.
``validation_timeout`` is an optional 30..3600 second total subprocess budget.
The HTTP surface must expose submit(name), never subprocess arguments or reports.
READY means a fresh real checkpoint forward on a fresh native observation. It is
not a completed native policy episode or a benchmark score.
"""
from __future__ import annotations

from local_platform.persistence.business_queue import notify_submission
from local_platform.qualification_requests import local_qualification_request
from local_platform.native.source_identity import execution_sources
import argparse
import numpy as np
import hashlib
import json
from pathlib import Path
from local_platform.installation_paths import NATIVE_BINDING_PATHS, installation_fields, installation_path
import time
import uuid

from datetime import datetime, timezone

from . import io, policy
from local_platform.models.native_registry import NativeModelRegistry
from local_platform.native.environment import process_environment
from local_platform.native.qualification_inputs import http_error as _http, sha256 as _sha, snapshot as _snapshot
from .assets import AssetSnapshot, IMPLEMENTATION_FILES
from .native import renderer_environment

from local_platform.benchmarks.context import training_provenance
from local_platform.native.runtime_identity import runtime_identity as _runtime_identity

ROOT = Path(__file__).resolve().parents[2]
ALGORITHM = "pi05-libero"
PROFILE = io.PROFILE
PATH_FIELDS = ("binding_path", "model_python", "native_python", "native_source")
MAX_FILES = 20000


def owns_model(model):
    """Algorithm families may have multiple incompatible checkpoint profiles."""
    return model.get("algorithm") == ALGORITHM and model.get("execution_profile") == PROFILE


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def bounded_json(path, maximum=1024 * 1024):
    with Path(path).open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("Qualification JSON exceeds its byte budget")
    return json.loads(data, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, sort_keys=True, allow_nan=False) + "\n")
    temporary.replace(path)


def platform_sources():
    """Repository code bound into RoboTwin model qualification."""
    names = ["local_platform/robotwin_execution/" + name
             for name in ("model_registry.py", "policy.py", "io.py", "native.py", "probe.py", "reference.py")]
    names.append("local_platform/benchmarks/context.py")
    names += ["local_platform/" + name for name in ("native/episode_media.py", "native/processes.py", "native/media.py", "runtime_paths.py", "native/runtime_identity.py")]
    names += ["local_platform/runners/" + name for name in ("robotwin.py", "robocasa.py")]
    return execution_sources([*names, *IMPLEMENTATION_FILES])


def _input_paths(binding, config, runtimes):
    source, model = Path(binding["source_root"]), Path(binding["model_root"])
    paths = [config["binding_path"], config["native_python"], config["model_python"],
             model / "installation.json", binding["tokenizer_path"]]
    paths += [source / relative for relative in binding["source_files_sha256"]]
    inventory = bounded_json(model / "installation.json", maximum=4 * 1024**2)
    paths += [policy._safe_file(model, item["path"]) for item in inventory["files"]]
    paths += [ROOT / name for name in platform_sources()]
    assets = Path(config["native_source"]) / "assets"
    paths += [assets / "runtime-assets.json", assets / "embodiments.zip.revision", assets / "objects.zip.revision"]
    paths += [p for p in (assets / "embodiments/aloha-agilex").rglob("*") if p.is_file()]
    descriptor = ROOT / "config/evaluation-protocols/robotwin-easy-hard.v2.json"
    paths.append(descriptor)
    frozen = bounded_json(descriptor, maximum=4 * 1024**2)
    paths += [Path(config["native_source"]) / item["path"] for item in frozen["sources"][0]["files"]]
    for runtime in runtimes.values():
        paths += runtime["metadata_files"]
    return paths


def verify_observation(native, observation, observation_path, config, runtime, environment):
    policy.decode_observation(observation)
    if (native.get("schema") != "robotwin-native-qualification-input.v1"
            or native.get("observation_sha256") != observation["observation_sha256"]
            or native.get("observation_file_sha256") != _sha(observation_path)
            or native.get("real_native_observation") is not True or native.get("seed") not in range(100000, 100003)
            or native.get("expert_valid") is not True or native.get("task_id") != "stack_blocks_two"
            or native.get("difficulty") != "easy" or native.get("cleanup_complete") is not True
            or native.get("identity", {}).get("profile") != PROFILE
            or native["identity"].get("python_version") != runtime["python_version"]
            or native["identity"].get("python_executable_sha256") != runtime["executable_sha256"]
            or native["identity"].get("source_path") != str(Path(config["native_source"]).resolve())
            or native["identity"].get("task_id") != "stack_blocks_two"
            or native["identity"].get("difficulty") != "easy"
            or native["identity"].get("protocol_id") != "robotwin-easy-hard.v2"
            or native["identity"].get("renderer_environment") != renderer_environment(environment)
            or {k.lower().replace("_", "-"): v for k, v in
                native["identity"].get("installed_versions", {}).items()} != runtime["versions"]):
        raise ValueError("Controlled native observation provenance mismatch")


def _verify_forward(report, binding, observation):
    identity = policy.binding_identity(binding)
    metadata, forward = report.get("metadata", {}), report.get("forward", {})
    if (report.get("schema") != "robotwin-pi05-forward.v1" or report.get("identity_sha256") != identity
            or report.get("shape") != [50, 14] or report.get("finite") is not True
            or report.get("model_ready") is not False or report.get("native_control_verified") is not False
            or metadata.get("profile") != PROFILE or metadata.get("identity_sha256") != identity
            or metadata.get("prediction_horizon") != 50 or metadata.get("action_width") != 14
            or metadata.get("model_ready") is not False or metadata.get("synthetic_worker")
            or metadata.get("source_revision") != binding["source_revision"]
            or metadata.get("runtime_packages") != binding["runtime_packages"]
            or metadata.get("python_version") != binding["python_version"]
            or metadata.get("config") != binding["config"]
            or forward.get("identity_sha256") != identity or type(forward.get("index")) is not int
            or forward["index"] != 1 or forward.get("real_model_forward") is not True
            or forward.get("observation_sha256") != observation["observation_sha256"]):
        raise ValueError("Real forward report differs from the frozen model/input identity")
    actions = policy._chunk(report["actions"])
    if not np.isfinite(actions).all():
        raise ValueError("Qualification forward requires a fully finite action chunk")
    if forward.get("actions_sha256") != hashlib.sha256(actions.astype("<f4").tobytes()).hexdigest():
        raise ValueError("Forward action digest mismatch")
    policy._validate_rng(forward["rng_before"])
    policy._validate_rng(forward["rng_after"])
    if forward["rng_before"]["key_data"] != [0, 0] or forward["rng_after"] == forward["rng_before"]:
        raise ValueError("Fresh real forward must advance the official initial RNG")


class RoboTwinModelRegistry(NativeModelRegistry):
    qualification_name = "RoboTwin"
    supervisor_pid_env = policy.QUALIFICATION_PARENT_ENV
    """One fixed model family; central model records reference immutable evidence."""


    owns = staticmethod(owns_model)

    def _config(self):
        config = dict(self.manager.config().get("robotwin_execution", {}))
        config.update(self.overrides)
        if not config.get("native_source"):
            runtime = self.manager.config().get("runtimes", {}).get("robotwin", {})
            config["native_source"] = runtime.get("source_path") or runtime.get("source")
        result = {}
        for key in PATH_FIELDS:
            value = config.get(key)
            if not value:
                raise ValueError(f"RoboTwin {key} requires a server path")
            value = installation_path(value, ROOT)
            # Keep interpreter symlinks: their venv path determines sys.prefix.
            result[key] = str(Path(value).parent.resolve() / Path(value).name)
        timeout = config.get("validation_timeout", 1800)
        if type(timeout) is not int or not 30 <= timeout <= 3600:
            raise ValueError("RoboTwin validation_timeout must be an integer in [30, 3600]")
        result["validation_timeout"] = timeout
        if "cuda_device" in config:
            raise ValueError("Move cuda_device selection to the execution resource pool")
        return result

    def _folder(self, identifier):
        if (not isinstance(identifier, str) or len(identifier) != 16
                or any(c not in "0123456789abcdef" for c in identifier)):
            raise _http(404, "未知 RoboTwin 模型资格")
        return self.models.directory / "models" / identifier

    def _owned(self, identifier):
        self._folder(identifier)
        model = self.models._get("models", identifier)
        if not self.owns(model):
            raise _http(409, "此模型不属于 RoboTwin 双臂资格登记")
        return model

    def catalog(self):
        registered = [m for m in self.models.list() if self.owns(m)]
        if registered:
            return self.model(registered[0]["id"])
        row = {"id": None, "name": "Official RoboTwin Pi0.5 Aloha AgileX", "algorithm": ALGORITHM,
               "model_kind": "vision_language_action", "execution_profile": PROFILE,
               "status": "BLOCKED", "error": None, "model_ready": False}
        try:
            config = self._config()
            if not Path(config["binding_path"]).is_file():
                row.update(status="NOT_INSTALLED", error="官方双臂 checkpoint 的冻结绑定尚未安装")
            else:
                row["error"] = "尚未执行真实原生输入与模型前向资格验证"
        except (OSError, ValueError, TypeError) as exc:
            row["error"] = str(exc)
        return dict(row, training_provenance=training_provenance("robotwin"))

    def submit(self, name=None, *, _identifier=None, idempotency_key=None):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            return cluster.model_qualifications.submit(self, 'robotwin', name=name, idempotency_key=idempotency_key)
        if name is not None and (not isinstance(name, str) or not 1 <= len(name) <= 120):
            raise _http(422, "模型名称需要 1–120 字符")
        if self.stop.is_set():
            raise _http(409, "资格服务正在停止")
        with local_qualification_request(self.models, "robotwin", idempotency_key, name) as (previous, remember):
            if previous is not None:
                return previous
            for model in self.models.list():
                if self.owns(model) and model["status"] == "VALIDATING":
                    return remember(model)
            identifier = _identifier or uuid.uuid4().hex[:16]
            folder = self._folder(identifier)
            folder.mkdir(parents=True)
            model = {"id": identifier, "name": name or "Official RoboTwin Pi0.5 Aloha AgileX",
                     "created_at": now(), "model_kind": "vision_language_action", "algorithm": ALGORITHM,
                     "execution_profile": PROFILE, "io_profile_id": PROFILE, "benchmark_id": "robotwin",
                     "status": "VALIDATING", "validation_stage": "queued", "error": None,
                     "model_ready": False, "native_control_verified": False, "validation": None,
                     "manifest_path": None, "manifest_sha256": None, "weights_sha256": None,
                     "training": training_provenance("robotwin")}
            try:
                config = self._config()
                for key in PATH_FIELDS:
                    expected = Path(config[key])
                    if not (expected.is_dir() if key == "native_source" else expected.is_file()):
                        raise ValueError(f"RoboTwin installation input is missing: {key}={expected}")
                binding = bounded_json(config["binding_path"], maximum=4 * 1024**2)
                binding = installation_fields(binding, NATIVE_BINDING_PATHS, ROOT)
                if binding.get("schema") != "robotwin-pi05-binding.v1":
                    raise ValueError("An official frozen RoboTwin Pi05 binding is required")
                frozen_binding = folder / "robotwin-binding.json"
                atomic_json(frozen_binding, binding)
                request = {"schema": "robotwin-qualification-request.v1", "model_id": identifier,
                           "config": config, "binding_sha256": _sha(frozen_binding),
                           "renderer_environment": renderer_environment(process_environment(config)),
                           "source_binding_sha256": _sha(config["binding_path"]),
                           "identity_sha256": policy.binding_identity(binding)}
                atomic_json(folder / "robotwin-request.json", request)
                model.update(binding_path=str(frozen_binding), identity_sha256=request["identity_sha256"],
                             manifest_path=str(folder / "robotwin-request.json"), manifest_sha256=digest(request),
                             weights_sha256=binding.get("checkpoint_manifest_sha256"), request_sha256=digest(request))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                model.update(status="BLOCKED", validation_stage="installation", error=str(exc), finished_at=now())
            self.models._save("models", remember(model))
            if model["status"] == "VALIDATING":
                notify_submission(self.queue, identifier, self.compute_lock)
            return model


    def _request(self, model):
        folder = self._folder(model["id"])
        request = bounded_json(folder / "robotwin-request.json")
        if digest(request) != model["request_sha256"] or request["config"] != self._config():
            raise ValueError("Server configuration or frozen qualification request changed")
        if request.get("renderer_environment") != renderer_environment(process_environment(request["config"])):
            raise ValueError("RoboTwin renderer environment changed; requalification is required")
        if (_sha(folder / "robotwin-binding.json") != request["binding_sha256"]
                or _sha(request["config"]["binding_path"]) != request["source_binding_sha256"]):
            raise ValueError("Frozen model binding changed")
        return request

    def model(self, identifier, require_ready=False):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            return cluster.model_qualifications.model(self, identifier, 'robotwin', require_ready=require_ready)
        model = self._owned(identifier)
        if model["status"] == "READY":
            try:
                self._request(model)
                path = self._folder(identifier) / "robotwin-qualification.json"
                proof = bounded_json(path, maximum=8 * 1024**2)
                if digest(proof) != model["qualification_sha256"]:
                    raise ValueError("Frozen qualification record changed")
                for path, expected in proof["evidence_sha256"].items():
                    if _sha(path) != expected:
                        raise ValueError("Frozen forward/native evidence changed")
                if _snapshot(proof["input_snapshot"]) != proof["input_snapshot"]:
                    raise ValueError("Installed model/source/runtime inputs changed; requalification is required")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # Preserve the accepted historical record; expose current eligibility separately.
                model = dict(model, status="BLOCKED", model_ready=False, qualified_status="READY", error=str(exc))
        if require_ready and model["status"] != "READY":
            raise _http(409, model.get("error") or "RoboTwin 模型尚未取得真实前向资格")
        return dict(model, training_provenance=training_provenance("robotwin"))

    def binding(self, identifier):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            profile = cluster.executor.resolve_profile('robotwin_model_validation', 'service.model_qualification')
            proof = cluster.model_qualifications.binding(identifier, profile)
            return {**proof['binding'], 'qualification_sha256': proof['qualification_sha256']}
        model = self.model(identifier, require_ready=True)
        config = self._request(model)["config"]
        return {"model_id": model["id"], "model_name": model["name"],
                "identity_sha256": model["identity_sha256"], "binding_path": model["binding_path"],
                "binding": bounded_json(Path(model["binding_path"]), maximum=4 * 1024**2),
                "qualification_sha256": model["qualification_sha256"],
                **({"cuda_device": config["cuda_device"]} if "cuda_device" in config else {}),
                **{key: config[key] for key in ("native_python", "model_python", "native_source")}}


    def execute(self, identifier):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            return cluster.model_qualifications.execute(self, identifier, 'robotwin')
        from local_platform.native.leases import reap_execution as _reap_execution
        model = self._owned(identifier)
        if model["status"] != "VALIDATING":
            return model
        cancelled = lambda: self.stop.is_set() or self._owned(identifier)["status"] != "VALIDATING"
        try:
            lease = self.compute_lock.claim("robotwin_model_validation", identifier, mode="gpu", cancel=cancelled,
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
            environment = lease.child_environment(process_environment(config))
            binding = bounded_json(folder / "robotwin-binding.json", maximum=4 * 1024**2)
            runtimes = {key: _runtime_identity(config[key + "_python"]) for key in ("model", "native")}
            if (runtimes["model"]["python_version"] != binding["python_version"]
                    or {k: runtimes["model"]["versions"].get(k) for k in policy.RUNTIME_PACKAGES}
                    != binding["runtime_packages"]):
                raise ValueError("Installed model runtime differs from the frozen binding")
            if (binding.get("python") != config["model_python"]
                    or binding.get("python_executable_sha256") != runtimes["model"]["executable_sha256"]):
                raise ValueError("Frozen model Python entrypoint/binary identity differs")
            paths = _input_paths(binding, config, runtimes)
            before = _snapshot(paths)
            deadline = time.monotonic() + config["validation_timeout"]
            with (folder / "robotwin-validation.log").open("x") as log:
                verify_command = [config["model_python"], "-u", "-m", "local_platform.robotwin_execution.policy",
                                  "validate-binding", "--binding", str(folder / "robotwin-binding.json"),
                                  "--parent-pid", "supervisor"]
                self._update(identifier, lease, validation_stage="installation_identity")
                self._run(identifier, verify_command, lease, deadline, cancelled, log, environment)
                self._update(identifier, lease, validation_stage="native_observation")
                self._run(identifier, [config["native_python"], "-u", "-m",
                    "local_platform.robotwin_execution.model_registry", "capture", "--source", config["native_source"],
                    "--output", str(folder / "robotwin-observation.json"), "--report", str(folder / "robotwin-native.json"),
                    "--parent-pid", "supervisor"],
                    lease, deadline, cancelled, log, environment)
                native = bounded_json(folder / "robotwin-native.json", maximum=4 * 1024**2)
                observation = bounded_json(folder / "robotwin-observation.json", maximum=policy.MAX_PACKET)
                verify_observation(native, observation, folder / "robotwin-observation.json", config, runtimes["native"], environment)
                self._update(identifier, lease, validation_stage="checkpoint_forward")
                self._run(identifier, [config["model_python"], "-u", "-m", "local_platform.robotwin_execution.policy",
                    "forward", "--binding", str(folder / "robotwin-binding.json"),
                    "--observation", str(folder / "robotwin-observation.json"),
                    "--report", str(folder / "robotwin-forward.json"), "--parent-pid", "supervisor"], lease, deadline, cancelled, log, environment)
                self._run(identifier, verify_command, lease, deadline, cancelled, log, environment)
            report = bounded_json(folder / "robotwin-forward.json")
            _verify_forward(report, binding, observation)
            self._request(model)
            if {key: _runtime_identity(config[key + "_python"]) for key in ("model", "native")} != runtimes:
                raise ValueError("Runtime identity changed during qualification")
            if _snapshot(paths) != before:
                raise ValueError("Model/source/runtime inputs changed during qualification")
            evidence = {str(folder / ("robotwin-" + name + ".json")): _sha(folder / ("robotwin-" + name + ".json"))
                        for name in ("request", "binding", "observation", "native", "forward")}
            proof = {"schema": "robotwin-model-qualification.v1", "model_id": identifier,
                     "identity_sha256": request["identity_sha256"], "execution_profile": PROFILE,
                     "runtimes": runtimes, "input_snapshot": before, "evidence_sha256": evidence,
                     "qualified_at": now(), "real_model_forward": True, "native_control_verified": False,
                     "benchmark_score": None, "scope": "real native three-camera input and 50x14 model forward only"}
            lease.assert_current()
            atomic_json(folder / "robotwin-qualification.json", proof)
            model = self._update(identifier, lease, status="READY", model_ready=True, validation_stage="complete",
                                 finished_at=now(), qualification_path=str(folder / "robotwin-qualification.json"),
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
    configure_worker('sapien')
    """Only executed in the dedicated native process while its parent owns a lease."""
    from .native import NativeRoboTwin
    if output.exists() or report.exists():
        raise ValueError("Fresh native qualification output paths are required")
    assets = AssetSnapshot(source, "easy")
    native = NativeRoboTwin(source, "stack_blocks_two", "easy")
    try:
        for seed in range(100000, 100003):
            assets.check()
            expert = native.expert(seed, 0)
            if expert["cleanup_error"]:
                raise ValueError("Native expert cleanup failed")
            if expert["plan_success"] and expert["check_success"] and not expert["error"]:
                break
        else:
            raise ValueError("No native qualification sample passed the three-candidate expert budget")
        native.reset(seed, 0, expert["episode_info"])
        observation = policy.encode_observation(io.observation(native.observation(), native.instruction))
        identity = native.identity
    finally:
        native.close()
    assets.check()
    atomic_json(output, observation)
    atomic_json(report, {"schema": "robotwin-native-qualification-input.v1", "task_id": "stack_blocks_two",
                        "difficulty": "easy", "seed": seed, "expert_valid": True, "candidate_budget": 3,
                        "real_native_observation": True, "cleanup_complete": True, "identity": identity,
                        "observation_sha256": observation["observation_sha256"], "observation_file_sha256": _sha(output)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("capture",))
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--parent-pid", type=policy.parent_pid_argument, required=True)
    args = parser.parse_args()
    policy.bind_parent_lifetime(args.parent_pid)
    _capture(args.source, args.output, args.report)


if __name__ == "__main__":
    main()
