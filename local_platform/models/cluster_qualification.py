"""Fresh whole-Pod model qualification; old host READY records grant no admission.

The original native pipelines run unchanged against an in-memory model store.
Their local stat snapshots remain race checks inside this Pod. The portable
proof binds image/profile and freshly hashed input bytes, never inode authority.
"""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
import hashlib
import json
import os
import sys
from pathlib import Path
import re
import threading
from types import SimpleNamespace
import uuid

from local_platform.persistence.business_queue import notify_submission
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.execution_errors import (QualificationProfileError, QualificationRegistrationConflict,
                                             ReplicaCacheStateError, VersionReadUnavailable)
from local_platform.read_cache import ReadCache


SCHEMA = "cluster-model-qualification.v1"
HANDLER = "service.model_qualification"
SCOPES = {"vla": "model_validation", "robotwin": "robotwin_model_validation", "robocasa": "robocasa_model_validation"}
MAX_PROOF_BYTES = 16 * 1024**2
MAX_PUBLICATION_CACHE_FAILURES = 6


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{16}", value):
        raise ValueError("Model qualification requires a registered 16-character model identity")
    return value


def _read(path):
    raw = Path(path).read_bytes()
    if len(raw) > MAX_PROOF_BYTES:
        raise ValueError("Model qualification proof exceeds its byte budget")
    return json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))


def _write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = _canonical(value)
    if len(raw) > MAX_PROOF_BYTES:
        raise ValueError("Model qualification proof exceeds its byte budget")
    with path.open("xb") as stream:
        stream.write(raw)


def _file_identity(path):
    path = Path(path)
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024**2):
            digest.update(chunk)
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError("Model qualification input changed while hashing")
    return {"sha256": digest.hexdigest(), "size_bytes": after.st_size}


class _MemoryModels:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True)
        self.lock = threading.RLock()
        self.records = {}
        from local_platform.worker_resources import reap_process
        self.terminate = reap_process

    def _get(self, table, identifier):
        if table != "models":
            raise ValueError("Qualification projection contains only model records")
        return deepcopy(self.records[identifier])

    def qualification_candidates(self):
        return [deepcopy(row) for row in self.records.values()
                if row["status"] in ("VALIDATING", "READY") or row.get("retained_model_artifact")]

    def validating_models(self):
        return [deepcopy(row) for row in reversed(self.records.values()) if row["status"] == "VALIDATING"]

    def latest_native_registration(self, algorithm, profile):
        return next((row["id"] for row in reversed(self.records.values())
                     if row.get("algorithm") == algorithm and row.get("execution_profile") == profile), None)

    def _save(self, table, value):
        if table != "models":
            raise ValueError("Qualification projection contains only model records")
        self.records[value["id"]] = deepcopy(value)

    def model(self, identifier):
        return self._get("models", identifier)

    def list(self):
        return deepcopy(list(self.records.values()))


class _PodLease:
    def __init__(self, allocation):
        self.allocation = allocation
        self.id = allocation.context.envelope["attempt_id"]
        self.fencing_token = allocation.context.envelope["fencing_token"]
        from local_platform.cluster_execution.profile_v2 import container_resources, paired_topology
        envelope = allocation.context.envelope
        self.cpu_slots = container_resources(envelope["requirements"], paired_topology(envelope))["cpu_slots"]
        self.gpu_uuid = allocation.context.environment.get("SIM_PLATFORM_ASSIGNED_GPU")
        self.released = False

    @property
    def pass_fds(self):
        self.assert_current()
        return ()

    def assert_current(self):
        self.allocation.context.check()
        if self.released:
            raise AttemptFenced("Pod's qualification allocation was already reclaimed")
        return self

    def child_environment(self, environment=None):
        from local_platform.execution_capacity.gpu import child_environment
        from local_platform.cluster_execution.pod import child_environment as private_environment
        self.assert_current()
        return private_environment(child_environment(self.gpu_uuid, environment, cpu_slots=self.cpu_slots))

    def release(self, outcome="completed"):
        from local_platform.cluster_execution.pod import reap_descendants
        reap_descendants()
        self.released = True


class _PodAllocation:
    """Use the already enforced container allocation, not a second local pool."""
    owner_pass_fds = ()

    def __init__(self, context):
        self.context, self.lease = context, None

    def assert_owner(self):
        self.context.check()

    def claim(self, scope, run_id, *, mode, cancel=None, **_):
        self.context.check()
        if mode != "gpu" or self.context.envelope["requirements"]["gpu_memory_mib"] <= 0:
            raise ValueError("Real checkpoint qualification requires the assigned whole GPU")
        if self.lease is not None:
            raise RuntimeError("Qualification may consume its Pod allocation exactly once")
        if cancel is not None and cancel():
            return None
        self.lease = _PodLease(self)
        return self.lease


def _runtime_settings(settings, context):
    result = {}
    for key in ("binding_path", "model_python", "native_python", "native_source"):
        value = settings[key]
        if key=="binding_path" and value.startswith("$model/"):
            from local_platform.cluster_execution.artifacts import ordinary
            mount = getattr(context,"model_mount",None)
            if not mount:
                raise AttemptFenced("Native binding requires its frozen model mount")
            result[key]=str(ordinary(mount["mount_root"],value[7:]))
            continue
        path = Path(value)
        if not path.is_absolute():
            path = context.runtime_root / path
        if ".." in path.parts or not path.is_relative_to(context.runtime_root):
            raise ValueError("Qualification runtime paths must remain inside the administrator's image root")
        result[key] = str(path)
    result["validation_timeout"] = min(settings.get("validation_timeout", 1800), context.envelope["deadline_seconds"])
    return result


def _inventory(paths, context):
    records = []
    for value in sorted(set(map(str, paths))):
        context.check()
        path = Path(value)
        if path.is_relative_to(context.output):
            # Generated requests/manifests are embedded in the immutable proof;
            # their per-attempt locations are never cross-Pod input authority.
            continue
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("Qualification inventory contains a noncanonical image location")
        mount = getattr(context,"model_mount",None)
        if mount and not (path.is_relative_to(context.runtime_root) or path.is_relative_to(mount["mount_root"])
                          or path==Path(sys.executable)):
            raise AttemptFenced("Object-backed qualification input is outside its image and frozen model mount")
        records.append({"path": str(path), **_file_identity(path)})
    if not records or len(records) > 20000:
        raise ValueError("Qualification requires a bounded nonempty content inventory")
    return records


def _model_mount(context):
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
    if context.envelope.get("payload",{}).get("schema") != OBJECT_SCHEMA:
        return None
    fixed = context.envelope["payload"].get("model_inputs")
    mount = getattr(context,"model_mount",None)
    if (not fixed or not mount or mount.get("layout_version")!=1 or any(mount.get(k)!=v for k,v in fixed.items())
            or not os.statvfs(mount["mount_root"]).f_flag & os.ST_RDONLY):
        raise AttemptFenced("Object-backed model execution requires newly frozen read-only model inputs")
    return mount


def run_qualification(invocation, context, *, paired_qualifier=None):
    model_mount = _model_mount(context)
    if set(invocation) - {"kind", "model_id", "algorithm", "name", "settings"}:
        raise ValueError("Unknown fixed qualification request field")
    kind, model_id = invocation.get("kind"), _identifier(invocation.get("model_id"))
    from local_platform.vla.resources import minimum_model_vram
    minimum = minimum_model_vram(invocation)
    from local_platform.cluster_execution.profile_v2 import paired_topology, policy_vram
    if minimum and policy_vram(context.envelope["requirements"], paired_topology(context.envelope)) < minimum:
        raise ValueError("Pod resource profile is below the known model minimum VRAM")
    if kind not in SCOPES or not isinstance(invocation.get("settings"), dict):
        raise ValueError("Model family requires administrator-owned image settings")
    if Path(__file__).resolve().parents[2] != context.runtime_root:
        raise ValueError("Qualification runtime root must match the imported immutable image code")
    # The callback client retains its token in memory; descendants need no copy.
    os.environ.pop("SIM_PLATFORM_WORKER_TOKEN", None)
    topology = context.envelope.get("profile_snapshot", {}).get("topology")
    if isinstance(topology, dict) and topology.get("kind") == "simulator-policy":
        if (kind, topology["adapter"]) not in {("robotwin", "pi05-robotwin"), ("robocasa", "pi05-robocasa")}:
            raise ValueError("Native qualification family differs from its policy adapter")
        if paired_qualifier is None:
            raise ValueError("Native qualification requires its paired image handler")
        settings = _runtime_settings(invocation["settings"], context)
        model, binding, inputs = paired_qualifier(invocation, context, settings)
        return _publish_proof(kind, model, binding, inputs, None, model_mount, context)
    models = _MemoryModels(context.output / "qualification")
    allocation = _PodAllocation(context)
    if kind == "vla":
        from local_platform.vla.control import PretrainedControl
        algorithm = invocation.get("algorithm")
        if algorithm not in invocation["settings"].get("algorithms", []):
            raise ValueError("VLA algorithm is not authorized by the image profile")
        registry = PretrainedControl(models, allocation)
        model = registry.submit(algorithm, _identifier=model_id)
    else:
        from importlib import import_module
        module = import_module("local_platform." + kind + "_execution.model_registry")
        registry_class = getattr(module, "RoboTwinModelRegistry" if kind == "robotwin" else "RoboCasaModelRegistry")
        settings = _runtime_settings(invocation["settings"], context)
        manager = SimpleNamespace(models=models, compute_lock=allocation, config=lambda: {kind + "_execution": settings})
        registry = registry_class(manager)
        model = registry.submit(invocation.get("name"), _identifier=model_id)
    if model["status"] != "VALIDATING":
        raise ValueError(model.get("error") or "Image model installation did not pass registration")
    context.report({"phase": "model_qualification", "model_id": model_id, "kind": kind})
    registry.execute(model_id)
    model = models.model(model_id)
    if model["status"] != "READY" or registry.processes or registry._pending_execution_cleanup:
        raise ValueError("The complete native qualification pipeline did not finish READY and reclaimed")
    context.check()
    folder = models.directory / "models" / model_id
    manifest = None
    if kind == "vla":
        from local_platform.models.control import ModelControl
        from local_platform.vla.catalog import paths, ROOT, observation_fixture
        from local_platform.vla.control import implementation_sources
        manifest = _read(folder / "manifest.json")
        binding = ModelControl.pretrained_binding(models, model_id, verify_weights=True)
        locations = paths(model["algorithm"])
        installation = _read(locations["checkpoint_dir"] / "installation.json")
        inputs = [locations["python"], locations["checkpoint_dir"] / "installation.json",
                  observation_fixture(ROOT), observation_fixture(ROOT).with_suffix(".json")]
        inputs += [locations["checkpoint_dir"] / row["path"] for row in installation["files"]]
        inputs += [ROOT / name for name in implementation_sources(model["algorithm"])]
    else:
        local_proof = _read(folder / (kind + "-qualification.json"))
        if local_proof.get("real_model_forward") is not True:
            raise ValueError("Qualification lacks a verified real native checkpoint forward")
        inputs = list(local_proof["input_snapshot"])
        binding = registry.binding(model_id)
        binding["binding_path"] = settings["binding_path"]
        binding.pop("qualification_sha256", None)
    return _publish_proof(kind, model, binding, inputs, manifest, model_mount, context)


def _publish_proof(kind, model, binding, inputs, manifest, model_mount, context):
    model_id = model["id"]
    content = _inventory(inputs, context)
    portable_model = {key: value for key, value in model.items()
                      if key not in {"qualification_path", "qualification_sha256", "manifest_path", "binding_path"}}
    proof = {"schema": SCHEMA, "model_id": model_id, "kind": kind,
        "profile_id": context.envelope["profile_id"], "profile_sha256": context.envelope["profile_sha256"],
        "image_digest": context.envelope["image_digest"], "real_model_forward": True,
        "native_control_verified": False, "model": portable_model, "manifest": manifest, "binding": binding,
        "input_content": content, "input_content_sha256": _digest(content)}
    if model_mount is not None:
        proof["model_mount"] = model_mount
    proof["qualification_sha256"] = _digest(proof)
    _write(context.output / "cluster-qualification.json", proof)
    return {"status": "succeeded", "cleanup_complete": True, "qualification": proof}


def _validate_proof(proof, profile_sha256, image_digest, model_id=None):
    if (not isinstance(proof, dict) or proof.get("schema") != SCHEMA
            or proof.get("real_model_forward") is not True or proof.get("kind") not in SCOPES
            or proof.get("profile_sha256") != profile_sha256 or proof.get("image_digest") != image_digest
            or (model_id is not None and proof.get("model_id") != model_id)):
        raise AttemptFenced("Model qualification belongs to a different image/profile or lacks real forward evidence")
    _identifier(proof.get("model_id"))
    if (_digest({key: value for key, value in proof.items() if key != "qualification_sha256"}) != proof.get("qualification_sha256")
            or _digest(proof.get("input_content")) != proof.get("input_content_sha256")
            or proof.get("model", {}).get("id") != proof["model_id"] or proof["model"].get("status") != "READY"):
        raise AttemptFenced("Portable model qualification content digest changed")
    return proof


def verify_proof(proof, context):
    mount = _model_mount(context)
    if proof.get("model_mount") != mount:
        raise AttemptFenced("Qualification belongs to a different model object or read-only mount layout")
    _validate_proof(proof, context.envelope["profile_sha256"], context.envelope["image_digest"])
    from local_platform.vla.resources import minimum_model_vram
    minimum = minimum_model_vram(proof["model"])
    from local_platform.cluster_execution.profile_v2 import paired_topology, policy_vram
    if minimum and policy_vram(context.envelope["requirements"], paired_topology(context.envelope)) < minimum:
        raise AttemptFenced("Consumer Pod resource profile is below the known model minimum VRAM")
    response = context.control.call("heartbeat", evidence={"qualification": {
        "model_id": proof["model_id"], "qualification_sha256": proof["qualification_sha256"]}})
    if response.get("cancelled"):
        raise AttemptFenced("Model qualification consumer was cancelled")
    content = proof["input_content"]
    if not isinstance(content, list) or not 1 <= len(content) <= 20000:
        raise ValueError("Portable qualification input inventory is invalid")
    from local_platform.cluster_execution.artifact_store.evaluation_inputs import qualified_model_paths
    published = qualified_model_paths(mount, content, context.runtime_root) if mount else set()
    for row in content:
        context.check()
        path = Path(row["path"])
        if not path.is_absolute() or ".." in path.parts:
            raise AttemptFenced("Invalid qualified image/model input path")
        if path not in published and _file_identity(path) != {
                "sha256": row.get("sha256"), "size_bytes": row.get("size_bytes")}:
            raise AttemptFenced("Qualified image/model input bytes changed")
    return proof


class _FrozenRegistry:
    def __init__(self, proof, context):
        self.proof = proof
        # This path is private to the Pod's emptyDir, but stable across attempts
        # so a frozen native invocation does not retain another Pod's output path.
        self.directory = Path("/tmp/sim-platform-qualified-models")
        if proof["kind"] == "vla":
            path = self.directory / "models" / proof["model_id"] / "manifest.json"
            if path.exists():
                if _read(path) != proof["manifest"]:
                    raise AttemptFenced("Qualification projection already contains different model content")
            else:
                _write(path, proof["manifest"])

    def model(self, model_id, **_):
        if model_id != self.proof["model_id"]:
            raise AttemptFenced("Requested model is outside the qualified projection")
        return deepcopy(self.proof["model"])

    def pretrained_binding(self, model_id, *, verify_weights=False):
        from local_platform.models.control import ModelControl
        return ModelControl.pretrained_binding(self, model_id, verify_weights=verify_weights)

    def evaluation_binding(self, model_id, task_id=None, init_state_index=0, episodes=1):
        from local_platform.models.control import ModelControl
        return ModelControl.evaluation_binding(self, model_id, task_id, init_state_index, episodes)

    def policy_config(self, run):
        from local_platform.models.control import ModelControl
        return ModelControl.policy_config(self, run)

    def list(self):
        return [deepcopy(self.proof["model"])]

    def _get(self, table, identifier):
        if table != 'models':
            raise ValueError('Qualified projection only contains its model record')
        return self.model(identifier)

    def binding(self, model_id):
        self.model(model_id)
        return {**deepcopy(self.proof["binding"]), "qualification_sha256": self.proof["qualification_sha256"]}


def frozen_registry(proof, context):
    verify_proof(proof, context)
    return _FrozenRegistry(proof, context)


def serial_model_options(service):
    cluster = getattr(service.manager, "cluster_execution", None)
    if cluster is None:
        return service.option_models()
    return cluster.model_qualifications.serial_options(service)


class ClusterModelQualifications:
    def __init__(self, cluster_service):
        self.service, self.executor = cluster_service, cluster_service.executor
        self.directory = self.executor.store.directory / "models"
        self.native_manifests = ReadCache(max_entries=16)
        self.released_proofs = ReadCache(max_entries=32)

    def _profile(self, kind, *, algorithm=None, model=None):
        if model is not None:
            profile = self.executor.configuration.profiles.get(model.get("cluster_profile_id"))
            if (profile is None or model.get("cluster_profile_sha256") != profile.sha256
                    or model.get("cluster_image_digest") != profile.image or HANDLER not in profile.handlers):
                raise AttemptFenced("Frozen qualification profile changed; register a new model")
        else:
            route = SCOPES[kind]
            selected = route + "." + algorithm if kind == "vla" and isinstance(algorithm, str) else route
            if selected in self.executor.configuration.routes:
                route = selected
            profile = self.executor.resolve_profile(route, HANDLER)
        if kind not in profile.qualification:
            raise ValueError("Administrator must configure model qualification for this image family")
        return profile

    def serial_options(self, service):
        """Keep the latest diagnosis plus one verified choice per configured profile."""
        from importlib import import_module
        from local_platform.benchmarks.context import training_provenance
        from local_platform.cluster_execution.model_profile import registered_profile

        kind = {"robotwin_serial_native": "robotwin", "robocasa_serial_native": "robocasa"}[service.source]
        family = import_module("local_platform." + kind + "_execution.model_registry")
        registry = service.registry
        candidates = registry.models.native_registration_options(family.ALGORITHM, family.PROFILE)
        if not candidates:
            robot = {"robotwin": "Aloha AgileX", "robocasa": "PandaOmron"}[kind]
            row = dict(id=None, name=f"Official {registry.qualification_name} Pi0.5 {robot}",
                       algorithm=family.ALGORITHM, model_kind="vision_language_action",
                       benchmark_id=kind, execution_profile=family.PROFILE, model_ready=False,
                       native_control_verified=False, training_provenance=training_provenance(kind),
                       status="BLOCKED", error="等待在集群目标镜像中执行真实输入和前向验证")
            try:
                self._profile(kind)
            except ValueError:
                row.update(status="NOT_INSTALLED", error="集群尚未配置可用的模型资格验证路由")
            return [row]

        config = self.executor.configuration
        releases = getattr(config, "release_model_qualifications", {})
        warmups = getattr(config, "evaluation_warmup_seconds", {})
        seen, options = set(), []
        for identifier, original in candidates:
            selected = releases.get(identifier, {}).get("profile_id", original)
            if options and (selected in seen or selected not in config.profiles):
                continue
            try:
                item = registry.model(identifier)
            except VersionReadUnavailable:
                if options:
                    continue
                item = dict(registry._owned(identifier), status="BLOCKED", model_ready=False,
                            qualified_status="READY", error="暂时无法读取已登记的资格证明，请稍后重试")
            profile = registered_profile(config, item)
            if profile:
                if profile.id in seen:
                    continue
                seen.add(profile.id)
                if profile.id in warmups:
                    item = dict(item, warmup_idle_seconds=warmups[profile.id])
            elif options:
                continue
            options.append(item)
        return options

    def pretrained_inputs(self, algorithm, checkpoint, registered):
        """Project fixed object inputs and prior target evidence without reading worker-local paths."""
        from local_platform.vla.artifacts import expected_installation
        from local_platform.vla.catalog import owns_model
        from local_platform.vla.resources import require_model_vram

        try:
            profile = self._profile("vla", algorithm=algorithm)
            require_model_vram(profile, {"algorithm": algorithm})
            if algorithm not in profile.qualification["vla"]["algorithms"] or not profile.model_artifact:
                raise ValueError("此模型尚未在当前项目配置固定输入版本")
            manifest = self.executor.artifacts.resolve("default", profile.model_artifact["ref"])
            prefix = f"checkpoints/{checkpoint}/"
            files = {f["path"]: f["size_bytes"] for f in manifest["files"]}
            if (manifest["sha256"] != profile.model_artifact["sha256"]
                    or not files.get(prefix + "installation.json")
                    or not all(files.get(prefix + name) for name in expected_installation(algorithm)["files"])
                    or not all(files.get("fixtures/libero10-task0-init0." + ext) for ext in ("json", "npz"))):
                raise ValueError("固定对象缺少模型安装清单或真实 LIBERO 观测样本")
        except (KeyError, ValueError) as exc:
            return {"installation_status": "NOT_INSTALLED", "installation_error": str(exc), "error": str(exc),
                    "input_source": "cluster_artifact"}

        row = {"installation_status": "STAGED", "status": "STAGED", "installed_bytes": sum(files.values()),
               "input_source": "cluster_artifact", "input_revision": profile.model_artifact["ref"]}
        candidates = [m for m in registered if owns_model(m) and m.get("algorithm") == algorithm]
        model = next((m for m in candidates if (m.get("cluster_profile_sha256"), m.get("cluster_image_digest")) ==
                      (profile.sha256, profile.image)), None)
        if model is None:
            model = next((m for m in candidates if m.get("retained_model_artifact") == profile.model_artifact), None)
        if model is None:
            return row
        row.update(model_id=model["id"], validation_stage=model.get("validation_stage"), validation_created_at=model.get("created_at"))
        if model["status"] == "READY":
            try:
                self._verify_registered(model, profile)
            except AttemptFenced as exc:
                row.update(validated_installation_matches=False, error=str(exc))
            else:
                row.update(status="READY", validated_installation_matches=True)
        elif model["status"] in ("VALIDATING", "REJECTED"):
            row.update(status=model["status"], error=model.get("error"))
        return row

    def submit(self, control, kind, *, algorithm=None, name=None, idempotency_key=None):
        from fastapi import HTTPException
        from local_platform.native.serde import now
        from local_platform.benchmarks.context import training_provenance
        if kind not in SCOPES:
            raise ValueError("Unknown qualification family")
        if control.stop.is_set():
            raise HTTPException(503, "模型验证服务正在停止", headers={"Retry-After": "2"})
        if name is not None and (not isinstance(name, str) or not 1 <= len(name) <= 120):
            raise ValueError("Model name must contain 1..120 characters")
        key_sha = _digest([kind, idempotency_key]) if idempotency_key is not None else None
        from local_platform.vla.resources import require_model_vram
        with control.models.lock, getattr(control.models, "db", nullcontext()):
            if key_sha is not None and not control.models.db.in_transaction:
                control.models.db.execute("BEGIN IMMEDIATE")
            try:
                profile = self._profile(kind, algorithm=algorithm)
                require_model_vram(profile, {"algorithm": algorithm})
                if kind == "vla":
                    from local_platform.vla.catalog import MODELS, PUBLIC_PRETRAINED
                    if algorithm not in MODELS or algorithm not in profile.qualification[kind]["algorithms"]:
                        raise ValueError("VLA algorithm is not authorized by this execution profile")
            except ValueError as exc:
                if key_sha is not None:
                    accepted = control.models.db.execute(
                        "SELECT 1 FROM qualification_requests WHERE key_sha256=?", (key_sha,)).fetchone()
                    if accepted:
                        raise HTTPException(409, "原资格请求已不符合当前执行配置，恢复配置后可重试") from exc
                raise QualificationProfileError(str(exc)) from exc
            if kind == "vla":
                from local_platform.integration.native_profile import IO_PROFILE
                execution_profile, benchmark = IO_PROFILE, "libero"
                name = MODELS[algorithm]["name"]
                training = dict(PUBLIC_PRETRAINED)
            else:
                from importlib import import_module
                module = import_module("local_platform." + kind + "_execution.model_registry")
                algorithm, execution_profile, benchmark = module.ALGORITHM, module.PROFILE, kind
                name = name or ("Official " + kind + " cloud qualification")
                training = training_provenance(benchmark)
            request_sha = _digest([kind, algorithm, name, profile.id, profile.sha256, profile.image])

            def remember(model):
                if key_sha is not None:
                    control.models.db.execute(
                        "INSERT INTO qualification_requests(key_sha256,request_sha256,model_id,qualification_round) "
                        "VALUES(?,?,?,?)", (key_sha, request_sha, model["id"], model.get("qualification_round", 1)))
                return model

            if key_sha is not None:
                db = control.models.db
                receipt = db.execute("SELECT request_sha256,model_id,qualification_round FROM qualification_requests "
                                     "WHERE key_sha256=?", (key_sha,)).fetchone()
                if receipt is not None:
                    model = control._owned(receipt[1])
                    if model.get("status") == "READY":
                        try:
                            model = self.project_registered(model)
                        except AttemptFenced as exc:
                            raise HTTPException(409, "原资格证明与当前登记不一致",
                                                headers={"Idempotency-Status": "terminal"}) from exc
                    if receipt[0] != request_sha:
                        if (model.get("algorithm") == algorithm and model.get("name") == name
                                and (model.get("cluster_profile_sha256") != profile.sha256
                                     or model.get("cluster_image_digest") != profile.image)):
                            raise HTTPException(409, "原资格请求的执行配置已变化，恢复配置后可重试")
                        raise HTTPException(409, "资格请求的参数或执行配置已改变",
                                            headers={"Idempotency-Status": "terminal"})
                    if (model.get("qualification_round", 1) != receipt[2]
                            or model.get("cluster_profile_sha256") != profile.sha256
                            or model.get("cluster_image_digest") != profile.image):
                        raise HTTPException(409, "原资格轮次已被替换", headers={"Idempotency-Status": "terminal"})
                    if model["status"] == "READY":
                        try:
                            self._verify_registered(model, profile)
                        except AttemptFenced as exc:
                            raise HTTPException(409, "原资格证明与当前登记不一致",
                                                headers={"Idempotency-Status": "terminal"}) from exc
                    return model
            enrolled, pending = [], None
            archive = getattr(profile, "model_artifact", None)
            for model in control.models.qualification_candidates():
                if (model.get("cluster_model_kind") == kind and model.get("algorithm") == algorithm
                        and model.get("status") == "VALIDATING" and model.get("cluster_profile_sha256") == profile.sha256
                        and model.get("cluster_image_digest") == profile.image):
                    pending = model
                if (kind in ("robotwin", "robocasa") and model.get("cluster_model_kind") == kind
                        and model.get("algorithm") == algorithm and model.get("status") == "READY"
                        and model.get("cluster_profile_sha256") == profile.sha256
                        and model.get("cluster_image_digest") == profile.image and not model.get("retained_model_artifact")):
                    try:
                        self._verify_registered(model, profile)
                    except AttemptFenced:
                        # A fresh request may requalify a model whose proof no longer matches.
                        continue
                    return remember(model)
                if (archive and model.get("retained_model_artifact") == archive
                        and model.get("algorithm") == algorithm
                        and model.get("benchmark_id") == benchmark and model.get("execution_profile") == execution_profile):
                    enrolled.append(model)
            if len(enrolled) > 1:
                raise QualificationRegistrationConflict("The target profile identifies more than one restored model registration")
            original = enrolled[0] if enrolled else {}
            if pending and (not original or pending["id"] == original["id"]):
                return remember(pending)
            if original.get("status") == "VALIDATING":
                raise QualificationRegistrationConflict("The restored model already has a pending qualification on a different profile")
            predecessor = original.get("previous_qualification_attempt")
            if original.get("status") == "READY":
                released = self.project_registered(original)
                if released is not original:
                    if (released["cluster_profile_sha256"], released["cluster_image_digest"]) != (profile.sha256, profile.image):
                        raise QualificationRegistrationConflict("This model is qualified for another released profile")
                    return remember(released)
                old_profile, old_image = original.get("cluster_profile_sha256"), original.get("cluster_image_digest")
                prior = self.executor.store.verify_qualification(original["id"], original.get("cluster_qualification_sha256"),
                                                                 profile_sha256=old_profile, image_digest=old_image)
                if (old_profile, old_image) == (profile.sha256, profile.image):
                    return remember(original)
                predecessor = prior["attempt_id"]
            identifier = _identifier(original["id"]) if original else uuid.uuid4().hex[:16]
            model = {"id": identifier, "name": original.get("name", name), "created_at": original.get("created_at", now()),
                "algorithm": algorithm,
                "model_kind": "vision_language_action", "benchmark_id": benchmark,
                "execution_profile": execution_profile, "io_profile_id": execution_profile,
                "status": "VALIDATING", "model_ready": False, "native_control_verified": False,
                "validation_stage": "queued", "validation": None, "error": None,
                "cluster_model_kind": kind, "cluster_profile_id": profile.id,
                "cluster_profile_sha256": profile.sha256, "cluster_image_digest": profile.image,
                "training": training, "manifest_path": None,
                "manifest_sha256": None, "weights_sha256": None}
            if original:
                model["retained_model_artifact"] = archive
                prior_round = original.get("qualification_round", 1 if original.get("cluster_model_kind") else 0)
                model["qualification_round"] = prior_round + 1
                if predecessor is not None:
                    model["previous_qualification_attempt"] = predecessor
            # The deferred FK commits the receipt together with registration and queue admission.
            remember(model)
            control.models._save("models", model)
        (self.directory / identifier).mkdir(parents=True, exist_ok=True)
        notify_submission(control.queue, identifier, control.compute_lock)
        return model

    def execute(self, control, identifier, kind):
        from fastapi import HTTPException
        from local_platform.native.serde import now
        from local_platform.cluster_execution.models import document_digest
        from local_platform.cluster_execution.runner import (CompletedReplicaCacheError, CompletedResultUnavailable,
                                                             RemoteHandle, RemoteWorkerRunner)
        from local_platform.persistence.business_queue import ControllerDetached, current_work
        model = control._owned(identifier)
        if model["status"] != "VALIDATING":
            return model
        round_number = model.get("qualification_round", 1)
        run_id = "qualification-" + identifier
        if round_number > 1:
            run_id += f"-round-{round_number}"

        def active(record):
            return record["status"] == "VALIDATING" and record.get("qualification_round", 1) == round_number

        def cancelled():
            return control.stop.is_set() or not active(control._owned(identifier))

        failure_status = "REJECTED" if kind == "vla" else "BLOCKED"
        try:
            profile = self._profile(kind, model=model)
            from local_platform.vla.resources import require_model_vram
            require_model_vram(profile, model)
            scope = SCOPES[kind]
            invocation = {"kind": kind, "model_id": identifier, "name": model["name"]}
            if kind == "vla":
                invocation["algorithm"] = model["algorithm"]
            runner = RemoteWorkerRunner(self.service)
            publication_attempt = model.get("publication_attempt_id")

            def completed_handle(attempt):
                envelope = attempt["envelope"]
                # Use the same trusted reconstruction as a recovered business submission.
                # It includes the image-owned settings that were added to the caller's invocation.
                request = self.executor.frozen_request(handler=HANDLER, profile_id=profile.id,
                                                        payload=dict(envelope["payload"], invocation=invocation))
                # The stopped worker used the callback in its sealed envelope.
                request["callback_url"] = envelope["callback_url"]
                if (attempt["scope"] != scope or attempt["run_id"] != run_id
                        or document_digest({"scope": scope, "run_id": run_id, **request}) != attempt["request_sha256"]):
                    raise AttemptFenced("Qualification publication differs from the original accepted work")
                return RemoteHandle(runner, attempt).assert_current(require_completed=True)

            if current_work() is not None and getattr(self.service, "detaching", False) is True:
                raise ControllerDetached()
            try:
                if publication_attempt is None:
                    result = runner.run(scope, run_id, HANDLER, invocation, route=scope, profile=profile,
                                        cancelled=cancelled)
                else:
                    self._profile(kind, model=model)
                    attempt = self.executor.store.get(publication_attempt)
                    result = runner.verify(completed_handle(attempt), attempt)
                with result as verified:
                    publication_attempt = verified.attempt["attempt_id"]
                    return self._publish(control, model, kind, profile, verified, cancelled)
            except (VersionReadUnavailable, ReplicaCacheStateError) as exc:
                if publication_attempt is None:
                    if not isinstance(exc, (CompletedResultUnavailable, CompletedReplicaCacheError)):
                        raise
                    publication_attempt = exc.attempt_id
                attempt = self.executor.store.get(publication_attempt)
                completed_handle(attempt)
                with control.models.lock, getattr(control.models, "db", nullcontext()):
                    current = control._owned(identifier)
                    if not active(current):
                        return current
                    cache_failure = isinstance(exc, ReplicaCacheStateError)
                    cache_failures = current.get("publication_cache_failures", 0) + 1 if cache_failure else 0
                    if cache_failures >= MAX_PUBLICATION_CACHE_FAILURES:
                        current.update(status=failure_status, model_ready=False, validation_stage="failed",
                                       publication_cache_failures=cache_failures, finished_at=now(),
                                       error="资格结果已封存，副本缓存持续无法安全读取。请由运维检查对应副本的缓存目录和索引")
                        return control.models._save("models", current)
                    delay = min(60, 2 * current.get("publication_retry_seconds", 1))
                    reason = ("资格结果已封存，待副本缓存恢复后继续发布" if cache_failure
                              else "资格结果已封存，待可安全读取后继续发布")
                    if (current.get("publication_attempt_id") != publication_attempt
                            or current.get("publication_retry_seconds") != delay
                            or current.get("publication_cache_failures", 0) != cache_failures):
                        current.update(publication_attempt_id=publication_attempt, validation_stage="publishing",
                                       publication_retry_seconds=delay, publication_cache_failures=cache_failures,
                                       model_ready=False, error=reason)
                        control.models._save("models", current)
                def still_current():
                    try:
                        latest = control._owned(identifier)
                    except HTTPException as exc:
                        if exc.status_code in {404, 409}:
                            return False
                        raise
                    return active(latest) and latest.get("publication_attempt_id") == publication_attempt
                control.dispatch_pool.defer_publication(identifier, delay, still_current)
                return current
        except Exception as exc:
            with control.models.lock, getattr(control.models, "db", nullcontext()):
                current = control._owned(identifier)
                if active(current):
                    current.update(status=failure_status, model_ready=False,
                                   validation_stage="failed", error=str(exc)[-3000:], finished_at=now())
                    control.models._save("models", current)
            raise

    def _publish(self, control, model, kind, profile, verified, cancelled):
        from local_platform.native.serde import now
        identifier = model["id"]
        round_number = model.get("qualification_round", 1)
        proof = verified.result.get("qualification")
        _validate_proof(proof, profile.sha256, profile.image, identifier)
        if verified.json("cluster-qualification.json", max_bytes=MAX_PROOF_BYTES) != proof:
            raise ValueError("Qualification result differs from its sealed proof file")
        with control.models.lock, getattr(control.models, "db", nullcontext()):
            if cancelled():
                raise AttemptFenced("Model qualification was cancelled before publication")
            verified.assert_current()
            folder = self.directory / identifier
            # A retained ID survives failed attempts even before the first qualification is recorded.
            if model.get("retained_model_artifact") or model.get("previous_qualification_attempt") is not None:
                from local_platform.cluster_execution.models import identifier as attempt_identifier
                folder = folder / "qualifications" / attempt_identifier(verified.attempt["attempt_id"])
            source = None
            if proof["manifest"] is not None:
                source = "qualification/models/" + identifier + "/manifest.json"
            elif kind != "vla" and proof["model"].get("manifest_sha256"):
                source = f"qualification/models/{identifier}/{kind}-request.json"
                if _digest(verified.json(source, max_bytes=1024**2)) != proof["model"]["manifest_sha256"]:
                    raise AttemptFenced("Native request differs from the qualified model manifest")
            if source is not None:
                verified.copy_file(source, folder / "manifest.json")
            verified.copy_file("cluster-qualification.json", folder / "cluster-qualification.json")
            self.executor.store.record_qualification(verified.attempt["attempt_id"], proof,
                                                     predecessor=model.get("previous_qualification_attempt"))
            changes = deepcopy(proof["model"])
            if "retained_model_artifact" in model:
                changes.update(retained_model_artifact=model["retained_model_artifact"], created_at=model["created_at"],
                               qualification_round=round_number)
            changes.update(cluster_model_kind=kind, cluster_profile_id=profile.id,
                cluster_profile_sha256=profile.sha256, cluster_image_digest=profile.image,
                cluster_qualification_sha256=proof["qualification_sha256"],
                qualification_sha256=proof["qualification_sha256"],
                qualification_path=str(folder / "cluster-qualification.json"),
                status="READY", model_ready=True, validation_stage="complete", finished_at=now())
            control.models._save("models", changes)
            return changes

    def binding(self, model_id, profile):
        return self._binding_and_directory(model_id, profile)[0]

    def _verify_registered(self, model, profile):
        if getattr(self.executor.configuration, "release_model_qualifications", {}).get(model["id"]):
            proof = self.binding(model["id"], profile)
            if proof["qualification_sha256"] != model.get("cluster_qualification_sha256"):
                raise AttemptFenced("Registered model differs from its release qualification")
        else:
            self.executor.store.verify_qualification(model["id"], model.get("cluster_qualification_sha256"),
                                                    profile_sha256=profile.sha256, image_digest=profile.image)

    def project_registered(self, model):
        """Use the immutable qualification selected by the deployed release for this model ID."""
        selections = getattr(getattr(self.executor, "configuration", None), "release_model_qualifications", {})
        if not selections or model.get("status") != "READY":
            return model
        selection = selections.get(model["id"])
        if not selection:
            return model
        profile = self.executor.configuration.profiles[selection["profile_id"]]
        proof, folder = self._released_binding(model["id"], profile, selection)
        if (proof["kind"] != model.get("cluster_model_kind")
                or proof["model"].get("algorithm") != model.get("algorithm")
                or proof["model"].get("weights_sha256") != model.get("weights_sha256")):
            raise AttemptFenced("Release qualification differs from the enrolled model or weights")
        qualified = {key: value for key, value in proof["model"].items() if key not in {"name", "created_at"}}
        return {**model, **qualified,
                "cluster_profile_id": profile.id, "cluster_profile_sha256": profile.sha256,
                "cluster_image_digest": profile.image, "cluster_qualification_sha256": proof["qualification_sha256"],
                "qualification_sha256": proof["qualification_sha256"], "qualification_path": str(folder / "cluster-qualification.json")}

    def _released_binding(self, model_id, profile, selection):
        try:
            return self._load_released_binding(model_id, profile, selection)
        except (KeyError, ValueError, FileNotFoundError) as error:
            raise AttemptFenced("当前发布的资格回执缺失或与配置不匹配") from error

    def _load_released_binding(self, model_id, profile, selection):
        from local_platform.cluster_execution.artifact_store.repository import artifact_ref
        from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
        if profile.id != selection["profile_id"] or self.executor.configuration.artifact_backend != "s3":
            raise AttemptFenced("Release model qualification belongs to another execution profile")
        original = self.executor.store.qualification_record(model_id)
        if original is None:
            raise AttemptFenced("Released model has no original enrollment")
        self.executor.store.verify_qualification(model_id, original["qualification_sha256"],
                                                profile_sha256=original["profile_sha256"], image_digest=original["image_digest"])
        attempt = self.executor.store.get(selection["attempt_id"])
        handle = RemoteHandle(RemoteWorkerRunner(self.service), attempt)
        handle.assert_current(require_completed=True)
        envelope = attempt["envelope"]
        previous = self.executor.store.get(original["attempt_id"])["envelope"]
        archive = previous.get("profile_snapshot", {}).get("model_artifact")
        if (not archive or archive != profile.model_artifact or archive != envelope.get("profile_snapshot", {}).get("model_artifact")
                or envelope["handler"] != HANDLER or envelope["payload"]["invocation"].get("model_id") != model_id
                or (envelope["profile_id"], envelope["profile_sha256"], envelope["image_digest"]) !=
                (profile.id, profile.sha256, profile.image)):
            raise AttemptFenced("Released attempt does not qualify the requested model, profile and image")
        path = self.directory / model_id / "qualifications" / selection["attempt_id"] / "cluster-qualification.json"
        files = self.executor.artifacts.domain_files
        rows = files.lookup(files.name(path))
        if (len(rows) != 1 or rows[0]["file_path"] != "cluster-qualification.json"
                or artifact_ref("default", rows[0]["artifact_id"], rows[0]["revision"]) !=
                (attempt.get("result") or {}).get("artifact_ref")):
            raise AttemptFenced("Released model proof is missing from its sealed worker publication")

        def load():
            if not files.confirms(path, rows[0]["sha256"]) or files.hydrate(path, max_bytes=MAX_PROOF_BYTES) != [path]:
                raise AttemptFenced("Released model proof differs from its sealed worker publication")
            return _validate_proof(_read(path), profile.sha256, profile.image, model_id)

        proof = self.released_proofs.get((model_id, profile.sha256, selection["attempt_id"], rows[0]["sha256"],
                                          attempt["result_sha256"]), load)
        if proof["qualification_sha256"] != selection["qualification_sha256"]:
            raise AttemptFenced("Released model qualification digest differs from its sealed proof")
        from local_platform.vla.resources import require_model_vram
        require_model_vram(profile, proof["model"])
        return proof, path.parent

    def artifact_binding(self, model):
        """Select the same published qualification as model admission on this replica."""
        kind = model.get("cluster_model_kind")
        if kind not in SCOPES:
            raise AttemptFenced("Registered model has no supported qualification family")
        proof, directory = self._binding_and_directory(model["id"], self._profile(kind, model=model))
        if proof["kind"] != kind or proof["qualification_sha256"] != model.get("cluster_qualification_sha256"):
            raise AttemptFenced("Registered model and current qualification differ")
        return proof, directory

    def retained_native_manifest(self, model, proof):
        """Older native qualifications retained the request in the sealed Worker output."""
        from local_platform.cluster_execution.artifact_store.sealed_files import SealedFiles
        from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA, ordinary
        from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner

        kind = proof["kind"]
        if kind not in {"robotwin", "robocasa"} or not model.get("manifest_sha256"):
            raise AttemptFenced("No native request is registered for this qualification")
        arguments = {"profile_sha256": proof["profile_sha256"], "image_digest": proof["image_digest"]}
        released = getattr(self.executor.configuration, "release_model_qualifications", {}).get(model["id"])
        if released:
            if released["qualification_sha256"] != proof["qualification_sha256"]:
                raise AttemptFenced("Native manifest belongs to a different released qualification")
            record = released
        else:
            record = self.executor.store.verify_qualification(model["id"], proof["qualification_sha256"], **arguments)
        attempt = self.executor.store.get(record["attempt_id"])
        runner = RemoteWorkerRunner(self.service)
        handle = RemoteHandle(runner, attempt)
        name = f"qualification/models/{model['id']}/{kind}-request.json"
        maximum = 1024**2

        def load():
            with runner.verify(handle, attempt) as verified:
                if verified.result.get("qualification") != proof:
                    raise AttemptFenced("Published model qualification differs from the registered record")
                entry = verified.file_row(name)
                if entry["size_bytes"] > maximum:
                    raise AttemptFenced("Native request exceeds the manifest read budget")
                return verified.directory, entry["size_bytes"], entry["sha256"]

        key = (model["id"], proof["qualification_sha256"], attempt["attempt_id"],
               attempt["result_sha256"], model["manifest_sha256"])
        handle.assert_current(require_completed=True)
        try:
            directory, size, checksum = self.native_manifests.get(key, load)
            if attempt["envelope"]["payload"].get("schema") == OBJECT_SCHEMA:
                # Cache full qualification verification only. The requested member must
                # still be readable from its registered version, even on a warm replica.
                repo = self.executor.artifacts
                publication = attempt["result"]
                candidate = None if getattr(self.executor, "reads_published_only", False) is True else handle.attempt_id
                revision = repo.resolve("default", publication["artifact_ref"], candidate=candidate)
                if revision["sha256"] != publication["artifact_manifest_sha256"]:
                    raise AttemptFenced("Native request belongs to a different object revision")
                objects = SealedFiles(repo.objects, revision["files"])
                entry = objects.row(name)
                if (entry["size_bytes"], entry["sha256"]) != (size, checksum):
                    raise AttemptFenced("Native request differs from its sealed member")
                content = objects.read(name, maximum)
            else:
                with ordinary(directory, name).open("rb") as stream:
                    content = stream.read(size + 1)
                if len(content) != size or hashlib.sha256(content).hexdigest() != checksum:
                    raise AttemptFenced("Native request differs from its sealed member")
            registered = _digest(json.loads(content))
            if registered != model["manifest_sha256"] or registered != proof["model"].get("manifest_sha256"):
                raise AttemptFenced("Native request differs from the registered manifest")
        except ReplicaCacheStateError:
            raise
        except (KeyError, FileNotFoundError, ValueError) as exc:
            raise AttemptFenced("Native request is missing or invalid in the sealed output") from exc
        handle.assert_current(require_completed=True)
        if released:
            self._released_binding(model["id"], self.executor.configuration.profiles[released["profile_id"]], released)
        else:
            self.executor.store.verify_qualification(model["id"], proof["qualification_sha256"], **arguments)
        return content

    def _binding_and_directory(self, model_id, profile):
        _identifier(model_id)
        released = getattr(self.executor.configuration, "release_model_qualifications", {}).get(model_id)
        if released:
            return self._released_binding(model_id, profile, released)
        root = self.directory / model_id
        record = self.executor.store.qualification_record(model_id)
        paths = [root / "cluster-qualification.json"]
        if record and (record["profile_sha256"], record["image_digest"]) == (profile.sha256, profile.image):
            from local_platform.cluster_execution.models import identifier
            paths.insert(0, root / "qualifications" / identifier(record["attempt_id"]) / "cluster-qualification.json")
        for path in paths:
            if path.resolve() != path.absolute():
                raise AttemptFenced("Model qualification path contains a symbolic link")
            if getattr(self.executor.configuration, "artifact_backend", "pvc") == "s3":
                if self.executor.artifacts.domain_files.hydrate(path, max_bytes=MAX_PROOF_BYTES) == [path]:
                    break
            elif path.is_file():
                break
        else:
            raise AttemptFenced("Model has no retained target qualification proof")
        proof = _read(path)
        _validate_proof(proof, profile.sha256, profile.image, model_id)
        from local_platform.vla.resources import require_model_vram
        require_model_vram(profile, proof["model"])
        self.executor.store.verify_qualification(model_id, proof["qualification_sha256"],
                                                profile_sha256=profile.sha256, image_digest=profile.image)
        return proof, path.parent

    def model(self, control, identifier, kind, *, require_ready=False):
        model = control._owned(identifier)
        if model["status"] == "READY":
            try:
                projected = self.project_registered(model)
                if projected is model:
                    self.binding(identifier, self._profile(kind, model=model))
                model = projected
            except VersionReadUnavailable:
                raise
            except (OSError, ValueError, AttemptFenced) as exc:
                model.update(status="BLOCKED", model_ready=False, qualified_status="READY",
                             error="Target-image qualification required: " + str(exc))
        if require_ready and model["status"] != "READY":
            raise ValueError(model.get("error") or "Model has no current target-image qualification")
        return model
