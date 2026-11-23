"""Fresh image-bound fixed-instance plans and whole-Pod policy/simulation runs."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid

from local_platform.cluster_execution.artifacts import canonical, file_identity, ordinary
from local_platform.native.content import digest
from local_platform.cluster_execution.models import AttemptFenced

HANDLER = "service.resource_evaluation"
PREFLIGHT = "service.resource_evaluation_preflight"
ROUTE = "qualified_composed_instances"


def _target_execution(context):
    from .identity import implementation_identity
    from .worker import runtime_identity
    identity = runtime_identity()
    source = identity["source_runtime_identity"]
    return {"python": sys.executable, "python_version": source["versions"]["python"],
            "versions": {key: source["versions"][key] for key in ("numpy", "mujoco")},
            "composed_runtime_identity": source, "evaluation_runtime_identity": identity,
            "code_sha256": implementation_identity(),
            "cluster": {"image_digest": context.envelope["image_digest"],
                        "profile_sha256": context.envelope["profile_sha256"],
                        "profile_id": context.envelope["profile_id"]}}


def freeze_resource(invocation, context):
    from local_platform.runs.cluster import manager_projection
    from local_platform.cluster_execution.pod import read_frozen_document
    if set(invocation) != {"document", "qualification_file"}:
        raise ValueError("Resource preflight requires target-image model qualification")
    document = read_frozen_document(invocation["document"], context, "cluster-resource-evaluation-preflight.v1")
    if set(document) != {"schema", "cluster", "model_id"}:
        raise ValueError("Unexpected resource preflight fields")
    manager = manager_projection({"id": context.envelope["run_id"], "status": "queued"}, context,
                                 invocation["qualification_file"])
    execution = _target_execution(context)
    policy = manager.models.evaluation_binding(document["model_id"])
    context.check()
    return {"status": "succeeded", "cleanup_complete": True, "execution": execution, "policy": policy}


PREFLIGHT_SCOPE = "resource_evaluation_preflight"


def _authorized_target(service, model_id):
    from local_platform.vla.resources import require_model_vram

    cluster = service.manager.cluster_execution
    model = service.manager.models.model(model_id)
    if model.get("status") != "READY" or model.get("model_kind") != "vision_language_action":
        raise AttemptFenced("The enrolled model is no longer qualified")
    profile = cluster.profile_for_model(model_id, service.manager.models, HANDLER, ROUTE)
    if PREFLIGHT not in profile.handlers or HANDLER not in profile.handlers:
        raise AttemptFenced("The current profile does not authorize fixed-instance evaluation")
    require_model_vram(profile, model)
    proof = cluster.model_qualifications.binding(model_id, profile)
    return cluster, profile, proof


def _preflight_binding(verified, model_id, profile, proof):
    execution, fixed = verified.result["execution"], verified.result["policy"]
    identity = {"image_digest": profile.image, "profile_sha256": profile.sha256, "profile_id": profile.id}
    model = proof["model"]
    if (execution.get("cluster") != identity or fixed.get("model_id") != model_id
            or fixed["model_manifest_sha256"] != model["manifest_sha256"]
            or fixed["weights_sha256"] != model["weights_sha256"]):
        raise AttemptFenced("Resource preflight differs from the qualified image or model inputs")
    receipt = {"attempt_id": verified.attempt["attempt_id"], "result_sha256": verified.attempt["result_sha256"],
               "qualification_sha256": proof["qualification_sha256"]}
    return execution, fixed, receipt


def _sealed_preflight(cluster, model_id, profile, proof, receipt):
    from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner

    attempt = cluster.executor.store.get(receipt["attempt_id"])
    envelope = attempt["envelope"]
    if (receipt["qualification_sha256"] != proof["qualification_sha256"]
            or attempt["scope"] != PREFLIGHT_SCOPE or envelope["handler"] != PREFLIGHT
            or envelope["profile_sha256"] != profile.sha256 or envelope["image_digest"] != profile.image
            or attempt["state"] != "succeeded" or not attempt["cleanup_complete"]
            or attempt["result_sha256"] != receipt["result_sha256"]):
        raise AttemptFenced("Retained resource preflight no longer matches its qualification or attempt")
    runner = RemoteWorkerRunner(cluster)
    with runner.verify(RemoteHandle(runner, attempt), attempt) as verified:
        return _preflight_binding(verified, model_id, profile, proof)


def verify_execution(service, model_id, receipt):
    cluster, profile, proof = _authorized_target(service, model_id)
    return _sealed_preflight(cluster, model_id, profile, proof, receipt)


def target_identity(model_id, profile, proof):
    return digest([model_id, profile.id, profile.image, profile.sha256, proof["qualification_sha256"]])


def current_target(service, model_id):
    _, profile, proof = _authorized_target(service, model_id)
    return target_identity(model_id, profile, proof)


def freeze_execution(service, model_id, *, source=None, target_sha=None):
    """Recheck authority and reuse only the matching image's sealed worker result."""
    from contextlib import nullcontext
    from local_platform.cluster_execution.runner import RemoteWorkerRunner

    cluster, profile, proof = _authorized_target(service, model_id)
    target = target_identity(model_id, profile, proof)
    if target_sha is not None and target_sha != target:
        raise AttemptFenced("已受理校验的模型资格或目标镜像已变化")
    identity = {"image_digest": profile.image, "profile_sha256": profile.sha256}
    document = {"schema": "cluster-resource-evaluation-preflight.v1", "cluster": identity, "model_id": model_id}
    with service.plan_checks.cache_lock(target) if service.plan_checks else nullcontext() as cache:
        if cache is not None:
            prior = cache.execute("SELECT receipt FROM resource_preflight_cache WHERE identity_sha=%s", (target,)).fetchone()
            if prior:
                return _sealed_preflight(cluster, model_id, profile, proof, prior[0])
            prior = cache.execute("""SELECT payload::jsonb->'_cloud_preflight' FROM sim_runs.evaluation_plans
                WHERE payload::jsonb->>'model_id'=%s
                  AND payload::jsonb #>> '{_cloud_preflight,qualification_sha256}'=%s
                  AND payload::jsonb #>> '{execution,cluster,profile_sha256}'=%s
                ORDER BY created_at DESC,id DESC LIMIT 1""", (model_id, proof["qualification_sha256"], profile.sha256)).fetchone()
            if prior:
                value = _sealed_preflight(cluster, model_id, profile, proof, prior[0])
                _cache_receipt(cache, target, value[2])
                return value
        source = source or "resource-preflight-" + uuid.uuid4().hex
        with RemoteWorkerRunner(cluster).run(PREFLIGHT_SCOPE, source, PREFLIGHT,
                {"document": {"$input": "preflight.json"}, "qualification_file": {"$input": "qualification.json"}},
                inputs={"preflight.json": canonical(document), "qualification.json": canonical(proof)},
                route=ROUTE, profile=profile, cancelled=service.manager.stop.is_set) as verified:
            try:
                value = _preflight_binding(verified, model_id, profile, proof)
                if cache is not None:
                    _cache_receipt(cache, target, value[2])
                return value
            finally:
                verified.handle.cleanup_inputs()


def _cache_receipt(cache, target, receipt):
    from local_platform.persistence.controller_lease import check_write
    from psycopg.types.json import Jsonb

    check_write(cache)
    cache.execute("INSERT INTO resource_preflight_cache(identity_sha,receipt) VALUES(%s,%s)", (target, Jsonb(receipt)))


class ReadonlyInputs:
    """A view of sealed input bytes; no controller SQLite or writable asset store."""
    def __init__(self, root, binding, context):
        self.root, self.binding, self.context = Path(root), binding, context

    def verify(self, binding):
        if binding != self.binding or binding.get("identity_sha256") != digest(
                {key: value for key, value in binding.items() if key != "identity_sha256"}):
            raise ValueError("Resource input projection differs from the frozen binding")
        if not self.root.is_dir() or self.root.is_symlink():
            raise ValueError("Resource inputs require an ordinary directory")
        declared = {}
        for row in binding["files"]:
            name = row["path"]
            if name in declared:
                raise ValueError("Duplicate resource input")
            declared[name] = {key: row[key] for key in ("size_bytes", "sha256")}
            if file_identity(ordinary(self.root, name)) != declared[name]:
                raise ValueError("Resource input content changed")
        actual = set()
        for base, directories, names in os.walk(self.root, followlinks=False):
            if any((Path(base) / name).is_symlink() for name in directories):
                raise ValueError("Resource inputs cannot contain symbolic links")
            actual.update((Path(base) / name).relative_to(self.root).as_posix() for name in names)
        if actual != set(declared):
            raise ValueError("Resource projection contains undeclared or missing files")
        self.context.check()

    @contextmanager
    def prepare(self, binding, run_id):
        if run_id != self.context.envelope["run_id"]:
            raise AttemptFenced("Resource projection belongs to another run")
        self.verify(binding)
        try:
            yield {"directory": str(self.root), "pass_fds": ()}
        finally:
            self.verify(binding)


def run_resource(invocation, context):
    from local_platform.runs.cluster import manager_projection
    from local_platform.cluster_execution.pod import read_frozen_document
    from .service import ResourceEvaluationService, SOURCE
    if set(invocation) not in ({"document", "qualification_file"}, {"document", "qualification_file", "resource_inputs"}):
        raise ValueError("Resource execution requires its sealed plan, qualification and assets")
    document = read_frozen_document(invocation["document"], context, "cluster-resource-evaluation-invocation.v1")
    if set(document) != {"schema", "cluster", "run"}:
        raise ValueError("Unexpected resource execution fields")
    run = deepcopy(document["run"])
    binding = run["execution_binding"]
    if (run["id"] != context.envelope["run_id"] or run["status"] != "queued"
            or run.get("source_kind") != SOURCE or run["max_wall_seconds"] > context.envelope["deadline_seconds"]):
        raise ValueError("Resource run identity, state or wall budget differs")
    execution = _target_execution(context)
    if binding.get("cluster") != execution["cluster"] or any(binding[key] != execution[key]
            for key in ("python", "python_version", "versions")):
        raise ValueError("Resource target-image runtime changed; freeze a new plan")
    resource = binding["resource_binding"]
    if (binding["resource_evaluation_code_sha256"] != execution["code_sha256"]
            or resource["evaluation_runtime_identity"] != execution["evaluation_runtime_identity"]
            or resource["runtime_identity"] != execution["composed_runtime_identity"]):
        raise ValueError("Saved instance or evaluation source identity changed")
    manager = manager_projection(run, context, invocation["qualification_file"])
    fresh = manager.models.evaluation_binding(run["model_id"])
    if any(fresh[key] != binding["policy"][key]
           for key in ("model_id", "model_manifest_sha256", "weights_sha256", "runtime")):
        raise ValueError("Resource model differs from its target-image qualification")
    root = invocation.get("resource_inputs")
    if root is None:
        if resource["files"]:
            raise ValueError("Frozen resource files require the read-only input projection")
        root = context.output / "empty-resource-inputs"
        root.mkdir()
    leases = ReadonlyInputs(root, resource, context)
    leases.verify(resource)
    service = ResourceEvaluationService.__new__(ResourceEvaluationService)
    service.manager, service.store = manager, manager.store
    service.bindings = SimpleNamespace(leases=leases)
    try:
        with manager.policy_session(run["id"]) as policy:
            service.execute_environment(run["id"], policy)
        context.check()
        final = manager.store.get(run["id"])
        if final["status"] not in {"succeeded", "failed"} or not final.get("result"):
            raise ValueError("Resource environment did not produce a validated terminal result")
        return {"status": "succeeded", "cleanup_complete": True, "run": final,
                "artifact_prefix": "runs/" + run["id"]}
    finally:
        for process in (*manager.processes.values(), *manager.policy_processes.values()):
            manager.terminate(process)
        directory = context.output / "runs" / run["id"]
        for name in ("policy-private.json", "policy-client-private.json", "policy-ready-private.json", "request-private.json"):
            (directory / name).unlink(missing_ok=True)


def execute_resource(service, run_id):
    from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner, stage_tree
    from local_platform.native.serde import now
    manager, cluster = service.manager, service.manager.cluster_execution
    run = service.store.get(run_id, private=True)
    if run["status"] not in {"queued", "running"}:
        return
    service.prepare_run(run_id)
    profile = cluster.profile_for_model(run["model_id"], manager.models, HANDLER, ROUTE)
    binding = run["execution_binding"]
    identity = binding.get("cluster")
    if identity != {"image_digest": profile.image, "profile_sha256": profile.sha256, "profile_id": profile.id}:
        raise ValueError("Historical host resource plans require a new target-image freeze")
    runner = RemoteWorkerRunner(cluster)
    attempts = [row for row in cluster.executor.store.list() if row["scope"] == ROUTE and row["run_id"] == run_id]
    if attempts:
        attempt = max(attempts, key=lambda row: row["fencing_token"])
        handle = RemoteHandle(runner, attempt)
    else:
        proof = cluster.model_qualifications.binding(run["model_id"], profile)
        projected_run = {key: value for key, value in run.items()
                         if key not in {"_runtime_config", "_command_prefix", "_expected_versions"}}
        document = {"schema": "cluster-resource-evaluation-invocation.v1", "cluster": identity, "run": projected_run}
        invocation = {"document": {"$input": "run.json"}, "qualification_file": {"$input": "qualification.json"}}
        inputs = {"run.json": canonical(document), "qualification.json": canonical(proof)}
        with service.bindings.leases.prepare(binding["resource_binding"], run_id) as lease:
            inputs.update(stage_tree(lease["directory"], "assets"))
            if binding["resource_binding"]["files"]:
                invocation["resource_inputs"] = {"$input": "assets"}
            handle = runner.begin(ROUTE, run_id, HANDLER, invocation, inputs=inputs, route=ROUTE, profile=profile)
    with manager.proc_lock:
        if service.store.get(run_id)["status"] not in {"queued", "running"}:
            handle.cancel()
        else:
            service.store.update(run_id, status="running", started_at=run.get("started_at") or now(),
                                 execution_backend="kubernetes", remote_attempt_id=handle.attempt_id)
    verified = None
    try:
        verified = handle.wait(cancelled=lambda: manager.stop.is_set() or service.store.get(run_id)["status"] == "cancelled")
        prefix = "runs/" + run_id + "/"
        raw = verified.json(prefix + "result.json", max_bytes=2 * 1024**2)
        result = service.validate_result(raw, run, None, file_for=lambda name, limit: verified.path(prefix + name, maximum=limit))
        failed = result["execution_status"] != "completed"
        if verified.result["run"]["status"] != ("failed" if failed else "succeeded"):
            raise ValueError("Remote resource lifecycle differs from its validated result")
        with manager.proc_lock:
            if manager.stop.is_set() or service.store.get(run_id)["status"] != "running":
                raise AttemptFenced("Resource evaluation was cancelled before publication")
            verified.assert_current()
            output = manager.directory / "runs" / run_id
            for row in verified.manifest["files"]:
                if row["path"].startswith(prefix):
                    verified.copy_file(row["path"], output / row["path"][len(prefix):])
            service.store.update(run_id, status="failed" if failed else "succeeded", finished_at=now(), progress=1,
                completed_episodes=0 if failed else 1, result=result,
                error=json.dumps(result["episodes"][0].get("error"), ensure_ascii=False) if failed else None)
            service.store.log(run_id, "固定实例评估模型与模拟器已在同一Pod完成；产物通过摘要与冻结合同读回校验。")
    finally:
        if verified is not None:
            verified.close()
        if handle.attempt["cleanup_complete"]:
            handle.cleanup_inputs()
