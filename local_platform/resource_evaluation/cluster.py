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
from local_platform.data_assets.dataset import digest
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
    from local_platform.cluster_execution.evaluation import manager_projection
    from local_platform.cluster_execution.handlers import read_frozen_document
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


def freeze_execution(service, model_id):
    """The controller receives new identities; it never edits a historical plan."""
    from local_platform.cluster_execution.model_qualification import ClusterModelQualifications
    from local_platform.cluster_execution.runner import RemoteWorkerRunner
    cluster = service.manager.cluster_execution
    profile = cluster.profile_for_model(model_id, service.manager.models, HANDLER, ROUTE)
    from local_platform.native.resource_requirements import require_model_vram
    require_model_vram(profile, service.manager.models.model(model_id))
    proof = ClusterModelQualifications(cluster).binding(model_id, profile)
    identity = {"image_digest": profile.image, "profile_sha256": profile.sha256}
    document = {"schema": "cluster-resource-evaluation-preflight.v1", "cluster": identity, "model_id": model_id}
    verified = RemoteWorkerRunner(cluster).run("resource_evaluation_preflight", "resource-preflight-" + uuid.uuid4().hex,
        PREFLIGHT, {"document": {"$input": "preflight.json"}, "qualification_file": {"$input": "qualification.json"}},
        inputs={"preflight.json": canonical(document), "qualification.json": canonical(proof)},
        route=ROUTE, profile=profile, cancelled=service.manager.stop.is_set)
    try:
        execution, fixed = verified.result["execution"], verified.result["policy"]
        if (execution.get("cluster") != {**identity, "profile_id": profile.id}
                or fixed.get("model_id") != model_id):
            raise ValueError("Resource preflight must use the execution profile and qualified model")
        receipt = {"attempt_id": verified.attempt["attempt_id"], "result_sha256": verified.attempt["result_sha256"],
                   "qualification_sha256": proof["qualification_sha256"]}
        return execution, fixed, receipt
    finally:
        verified.handle.cleanup_inputs()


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
    from local_platform.cluster_execution.evaluation import manager_projection
    from local_platform.cluster_execution.handlers import read_frozen_document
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
    from local_platform.cluster_execution.model_qualification import ClusterModelQualifications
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
        handle = RemoteHandle(runner, attempt, Path(runner.configuration.controller_input_root) /
                              attempt["envelope"]["payload"]["input_subdirectory"])
    else:
        proof = ClusterModelQualifications(cluster).binding(run["model_id"], profile)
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
    try:
        verified = handle.wait(cancelled=lambda: manager.stop.is_set() or service.store.get(run_id)["status"] == "cancelled")
        prefix = "runs/" + run_id + "/"
        raw = verified.json(prefix + "result.json", max_bytes=2 * 1024**2)
        result = service.validate_result(raw, run, verified.directory / "runs" / run_id)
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
        if handle.attempt["cleanup_complete"]:
            handle.cleanup_inputs()
