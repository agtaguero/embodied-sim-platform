"""Whole-Pod generic policy/environment execution with an in-memory run view."""
from copy import deepcopy
from contextlib import nullcontext
import json
from pathlib import Path
import threading

from local_platform.cluster_execution.artifacts import canonical, digest


class MemoryRunStore:
    def __init__(self, run, context):
        self.run, self.context = deepcopy(run), context
        self.lock = threading.RLock()

    def get(self, identifier, private=False):
        if identifier != self.run["id"]:
            raise ValueError("A Pod may access only its assigned run")
        with self.lock:
            value = deepcopy(self.run)
        return value if private else {key: item for key, item in value.items() if not key.startswith("_")}

    def update(self, identifier, **changes):
        self.get(identifier)
        self.context.check()
        with self.lock:
            self.run.update(changes)
        self.context.report({"phase": changes.get("status", self.run["status"]),
                             "completed_episodes": self.run.get("completed_episodes", 0)})
        return self.get(identifier)

    def log(self, identifier, message, level="info"):
        self.get(identifier)
        with (self.context.output / "evaluation-events.jsonl").open("ab") as stream:
            stream.write(canonical({"level": level, "message": str(message)[:16000]}) + b"\n")
        if (self.context.output / "evaluation-events.jsonl").stat().st_size > self.context.log_bytes:
            raise ValueError("Evaluation event log exceeds its byte budget")


def manager_projection(run, context, qualification_file=None, *, external_projection=None):
    from types import SimpleNamespace
    from local_platform.runs.manager import Manager
    from local_platform.cluster_execution.pod import child_environment
    manager = Manager.__new__(Manager)
    manager.directory, manager.store = context.output, MemoryRunStore(run, context)
    manager.proc_lock = threading.RLock()
    manager.processes, manager.policy_processes, manager.execution_leases = {}, {}, {}
    manager.stop = SimpleNamespace(is_set=context.cancelled)
    manager.thread = None
    def fds(_identifier):
        context.check()
        return ()
    manager.execution_fds = fds
    manager.execution_environment = lambda _identifier, environment=None: child_environment(
        {**(environment or {}), **context.environment})
    if external_projection is not None:
        if qualification_file is not None:
            raise ValueError("A run cannot select two policy projections")
        manager.models = external_projection
    elif qualification_file is not None:
        from local_platform.models.cluster_qualification import frozen_registry
        proof = json.loads(Path(qualification_file).read_bytes())
        manager.models = frozen_registry(proof, context)
    else:
        manager.models = None
    return manager


def _prepare(spec, context, qualification_file=None, *, external_projection=None):
    from local_platform import runtimes
    from local_platform.runs.models import RunCreate
    manager = manager_projection({"id": context.envelope["run_id"], "status": "queued"}, context, qualification_file,
                                 external_projection=external_projection)
    if spec.get("max_wall_seconds", 600) > context.envelope["deadline_seconds"]:
        raise ValueError("Requested evaluation wall time exceeds its trusted profile")
    manager.inspect = lambda: (runtimes.get_catalog({}), runtimes.probe_system({}))
    if spec.get("purpose") == "model_evaluation" and manager.models is None:
        raise ValueError("Generic model evaluation requires a fresh target-image model qualification")
    context.check()
    binding = manager.prepare(RunCreate.model_validate(spec))
    context.check()
    return binding


def _external_projection(invocation, context):
    if "external_file" not in invocation:
        if "external_settings" in invocation:
            raise ValueError("Managed host settings require an admitted external model")
        return nullcontext(None)
    if "qualification_file" in invocation:
        raise ValueError("A run cannot select both external and installed model qualification")
    from local_platform.model_entry.cluster import evaluation_projection
    return evaluation_projection(invocation["external_file"], context)


def freeze_evaluation(invocation, context):
    with _external_projection(invocation, context) as projection:
        return _freeze_evaluation(invocation, context, projection)


def _freeze_evaluation(invocation, context, projection):
    from local_platform.cluster_execution.pod import read_frozen_document
    if set(invocation) not in ({"document"}, {"document", "qualification_file"},
                               {"document", "external_file", "external_settings"}):
        raise ValueError("Generic evaluation preflight requires a newly frozen image request")
    document = read_frozen_document(invocation["document"], context, "cluster-evaluation-preflight.v1")
    if set(document) != {"schema", "cluster", "spec"}:
        raise ValueError("Unexpected generic preflight fields")
    binding = _prepare(document["spec"], context, invocation.get("qualification_file"), external_projection=projection)
    return {"status": "succeeded", "cleanup_complete": True, "binding": binding,
            "cluster": {"image_digest": context.envelope["image_digest"],
                        "profile_sha256": context.envelope["profile_sha256"],
                        "profile_id": context.envelope["profile_id"], "binding_sha256": digest(binding)}}


def run_evaluation(invocation, context):
    with _external_projection(invocation, context) as projection:
        return _run_evaluation(invocation, context, projection)


def _run_evaluation(invocation, context, projection):
    from local_platform.runs.models import RunCreate
    from local_platform.cluster_execution.pod import read_frozen_document
    if set(invocation) not in ({"document"}, {"document", "qualification_file"},
                               {"document", "external_file", "external_settings"}):
        raise ValueError("Generic execution requires its new image-bound document")
    document = read_frozen_document(invocation["document"], context, "cluster-evaluation-invocation.v1")
    run = document["run"]
    if run["id"] != context.envelope["run_id"] or run["status"] != "queued":
        raise ValueError("Generic execution run identity or state differs")
    spec = {key: run[key] for key in RunCreate.model_fields if key in run}
    binding = _prepare(spec, context, invocation.get("qualification_file"), external_projection=projection)
    if digest(binding) != document["cluster"]["binding_sha256"]:
        raise ValueError("Generic runtime/model identity changed; freeze a new plan")
    # Preserve the controller's frozen record, recording the Pod identity separately.
    with (context.output / "execution-binding.json").open("xb") as stream:
        stream.write(canonical(binding))
    run = {**run, "execution_binding": binding, "_expected_versions": binding["versions"],
           "_command_prefix": [binding["python"], "-u", "-m", "local_platform.worker"]}
    manager = manager_projection(run, context, invocation.get("qualification_file"), external_projection=projection)
    try:
        with manager.policy_session(run["id"]) as policy:
            manager.execute_environment(run["id"], policy)
        context.check()
        final = manager.store.get(run["id"])
        if final["status"] != "succeeded":
            raise ValueError("Generic environment did not finish successfully")
        return {"status": "succeeded", "cleanup_complete": True, "run": final,
                "artifact_prefix": "runs/" + run["id"]}
    finally:
        for process in (*manager.processes.values(), *manager.policy_processes.values()):
            manager.terminate(process)
        # Bearer material never becomes a published attempt artifact.
        directory = context.output / "runs" / run["id"]
        for name in ("policy-private.json", "policy-client-private.json", "policy-ready-private.json"):
            (directory / name).unlink(missing_ok=True)
