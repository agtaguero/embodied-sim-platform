"""Read-only checks for the private channel of a paired GPU trial. No credentials or client."""

import re

from local_platform.cluster_execution.executor import ClusterExecutor
from local_platform.cluster_execution.models import AttemptFenced, resource_quantity


class Review:
    """Collect independent omissions and contradictions without copying evidence into the report."""

    def __init__(self):
        self.blocked = set()
        self.missing = set()

    def require(self, record, field, expected, reason):
        if field not in record:
            self.missing.add(reason)
        elif type(record[field]) is not type(expected) or record[field] != expected:
            self.blocked.add(reason)

    def same(self, left, right, field, reason):
        if field not in right:
            self.missing.add(reason)
        else:
            self.require(left, field, right[field], reason)

    def one(self, entries, name, reason):
        found = [item for item in entries if item.get("name") == name]
        if not found:
            self.missing.add(reason)
        elif len(found) != 1:
            self.blocked.add(reason)
        else:
            return found[0]

    def report(self):
        state = "blocked" if self.blocked else "insufficient-evidence" if self.missing else "matches-observations"
        return {"state": state, "blocked_by": sorted(self.blocked), "missing": sorted(self.missing)}


def _owner(meta):
    # The caller has already verified a unique controlling Job UID.
    return next(o for o in meta["ownerReferences"] if o.get("controller") is True)


def _binding(meta):
    return (meta.get("labels", {}).get("execution.sim-platform.io/attempt"),
            meta.get("annotations", {}).get("execution.sim-platform.io/request-sha256"))


def _mount(review, container, name, root, read_only, reason):
    entries = container.get("volumeMounts", [])
    mount = review.one(entries, name, reason)
    for other in entries:
        path = other.get("mountPath", "")
        # A second mount could mask the socket or the envelope within an otherwise correct mount.
        if other is not mount and path and (path == root or path.startswith(root + "/")
                                            or root.startswith(path.rstrip("/") + "/")):
            review.blocked.add(reason)
    if mount is None:
        return
    review.require(mount, "mountPath", root, reason)
    if (mount.get("readOnly", False) is not read_only or mount.get("subPath") or mount.get("subPathExpr")
            or mount.get("mountPropagation", "None") != "None"):
        review.blocked.add(reason)


def _channel(review, container):
    env = container.get("env", [])
    initializer = container["name"] == "stage-inputs"
    if container.get("envFrom"):
        review.blocked.add("init-device-visibility" if initializer else "environment-source")
    uid = review.one(env, "SIM_PLATFORM_POD_UID", "pod-uid")
    if uid is not None:
        source = uid.get("valueFrom", {})
        ref = source.get("fieldRef", {})
        if (uid.get("value") or set(source) != {"fieldRef"} or ref.get("apiVersion", "v1") != "v1"
                or ref.get("fieldPath") != "metadata.uid"):
            review.blocked.add("pod-uid")
    fixed = {"SIM_PLATFORM_JOB_ENVELOPE_PATH": ("/var/run/sim-platform/envelope.json", "request-envelope")}
    names = {entry["name"] for entry in env}
    if initializer:
        if any(m.get("name") == "execution-ipc" for m in container.get("volumeMounts", [])):
            review.blocked.add("pair-ipc")
        if names & {"SIM_PLATFORM_CONTAINER_GPU_COUNT", "NVIDIA_DRIVER_CAPABILITIES"}:
            review.blocked.add("init-device-visibility")
        fixed.update(NVIDIA_VISIBLE_DEVICES=("void", "init-device-visibility"),
                     CUDA_VISIBLE_DEVICES=("", "init-device-visibility"))
    else:
        _mount(review, container, "execution-ipc", "/run/sim-pair", False, "pair-ipc")
        if names & {"NVIDIA_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES"}:
            review.blocked.add("device-environment")
        if container["name"] != "worker" and "SIM_PLATFORM_WORKER_TOKEN" in names:
            review.blocked.add("peer-credentials")
        caps = "compute,utility" if container["name"] == "policy" else "compute,utility,graphics,display"
        fixed.update(SIM_PLATFORM_CONTAINER_GPU_COUNT=("1", "device-environment"),
                     NVIDIA_DRIVER_CAPABILITIES=(caps, "device-environment"))
    for key, (expected, reason) in fixed.items():
        entry = review.one(env, key, reason)
        if entry is not None and ("valueFrom" in entry or entry.get("value", "") != expected):
            review.blocked.add(reason)
    _mount(review, container, "execution-request", "/var/run/sim-platform", True, "request-envelope")


def _pod_spec(review, profile, spec, job, staging):
    volumes = spec.get("volumes", [])
    ipc = review.one(volumes, "execution-ipc", "pair-ipc")
    if ipc is not None:
        if set(ipc) != {"name", "emptyDir"}:
            review.blocked.add("pair-ipc")
        elif "sizeLimit" not in ipc["emptyDir"]:
            review.missing.add("pair-ipc")
        elif resource_quantity(ipc["emptyDir"]["sizeLimit"]) != 1024**2:
            review.blocked.add("pair-ipc")
    request = review.one(volumes, "execution-request", "request-envelope")
    if request is not None:
        config = request.get("configMap", {})
        if set(request) != {"name", "configMap"} or config.get("items") or config.get("optional"):
            review.blocked.add("request-envelope")
        if job:
            review.require(config, "name", ClusterExecutor._names({"job_name": job})[1], "request-envelope")

    review.require(spec, "serviceAccountName", profile.service_account, "pod-isolation")
    review.require(spec, "automountServiceAccountToken", False, "pod-isolation")
    termination = profile.policy["budgets"]["termination_seconds"]
    review.require(spec, "terminationGracePeriodSeconds", termination, "termination")
    if (any(spec.get(k) for k in ("hostIPC", "hostPID", "hostNetwork", "shareProcessNamespace"))
            or any("hostPath" in volume for volume in volumes)):
        review.blocked.add("pod-isolation")
    identity = {"runAsUser": profile.run_as_user, "runAsGroup": profile.run_as_group, "fsGroup": profile.fs_group}
    for key, expected in identity.items():
        review.require(spec.get("securityContext", {}), key, expected, "process-identity")
    for container in (*spec["containers"], *spec["initContainers"]):
        security = container.get("securityContext", {})
        for key in ("runAsUser", "runAsGroup"):
            if key in security:
                review.require(security, key, identity[key], "process-identity")
        review.require(security, "allowPrivilegeEscalation", False, "container-isolation")
        caps = security.get("capabilities", {})
        review.require(caps, "drop", ["ALL"], "container-isolation")
        if security.get("privileged") or caps.get("add") or container.get("volumeDevices"):
            review.blocked.add("container-isolation")
        _channel(review, container)
        if container.get("args"):
            review.blocked.add("entrypoint")
        if container["name"] == "worker":
            review.require(container, "command", list(profile.command), "entrypoint")
        elif container["name"] == "stage-inputs" and staging is not None:
            python = "python" if staging else profile.command[0]
            command = [python, "-m", "local_platform.cluster_execution.artifact_store.worker_io"]
            review.require(container, "command", command, "entrypoint")
        elif not container.get("command"):
            review.missing.add("entrypoint")
        # The peer command can vary with the adapter and warmup. Compare its full
        # vector across observations and with the Job, without inventing a new registry.
        elif (not isinstance(container["command"], list) or len(container["command"]) < 2
              or any(not isinstance(arg, str) or not arg for arg in container["command"])
              or (container["name"] != "stage-inputs" and container["command"][0] != "python")):
            review.blocked.add("entrypoint")


def inspect_bindings(review, profile, pods, staging):
    """The Pod UID and the request digest jointly determine the RPC channel identity."""
    owners, requests, commands = set(), set(), {}
    for pod in pods:
        try:
            meta = pod["metadata"]
            owner = _owner(meta)
            job = owner.get("name")
            review.require(owner, "apiVersion", "batch/v1", "job-owner")
            if job:
                owners.add(job)
            else:
                review.missing.add("job-owner")
            attempt, digest = _binding(meta)
            if not attempt or not digest:
                review.missing.add("request-binding")
            elif not re.fullmatch("[0-9a-f]{64}", digest):
                review.blocked.add("request-binding")
            else:
                requests.add((attempt, digest))
            _pod_spec(review, profile, pod["spec"], job, staging)
            for container in pod["spec"]["containers"]:
                command = container.get("command")
                if command and commands.setdefault(container["name"], command) != command:
                    review.blocked.add("entrypoint")
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            review.blocked.add("malformed-pod-binding")
    if len(owners) > 1:
        review.blocked.add("job-owner")
    if len(requests) > 1:
        review.blocked.add("request-binding")


def _template(review, profile, template, pod, name):
    if "spec" not in template:
        review.missing.add("job-template")
        return
    spec, actual = template["spec"], pod["spec"]
    if spec.get("nodeName") or spec.get("resourceClaims") or spec.get("ephemeralContainers"):
        review.blocked.add("job-template")
    for field in ("restartPolicy", "nodeSelector", "priorityClassName"):
        review.same(spec, actual, field, "job-template")
    if spec.get("runtimeClassName") != actual.get("runtimeClassName"):
        review.blocked.add("job-template")
    for key in ("containers", "initContainers"):
        if key not in spec:
            review.missing.add("job-template")
            return
        if (len(spec[key]) != len(actual[key])
                or {c["name"] for c in spec[key]} != {c["name"] for c in actual[key]}):
            review.blocked.add("job-template")
        for row in actual[key]:
            target = review.one(spec[key], row["name"], "job-template")
            if target is None:
                continue
            for field in ("image", "command"):
                review.same(target, row, field, "job-template")
            if not target.get("resources") or not row.get("resources"):
                review.missing.add("job-reservation")
            else:
                try:
                    ClusterExecutor._validate_resources(target["resources"], row["resources"])
                except AttemptFenced:
                    review.blocked.add("job-reservation")
    _pod_spec(review, profile, spec, name, None)


def _status(review, status, pod):
    phase = pod["status"]["phase"]
    running = phase == "Running"
    for key, target in (("active", running), ("succeeded", phase == "Succeeded"),
                        ("failed", phase == "Failed"), ("terminating", False)):
        if target or key in status:  # Zero-valued Job counters are normally omitted.
            review.require(status, key, int(target), "job-counts")
    if "ready" in status and (type(status["ready"]) is not int or not 0 <= status["ready"] <= int(running)):
        review.blocked.add("job-counts")
    for outcome in ("failed", "succeeded"):
        pending = status.get("uncountedTerminatedPods", {}).get(outcome, [])
        if pending:
            if pending != [pod["metadata"]["uid"]] or outcome != phase.lower():
                review.blocked.add("job-counts")
            else:
                review.missing.add("job-counts")  # The Job controller has not settled this Pod yet.
    signals = {c["type"] for c in status.get("conditions", []) if c.get("status") == "True"}
    if running:
        if signals & {"FailureTarget", "SuccessCriteriaMet", "Failed", "Complete"}:
            review.blocked.add("job-condition")
    else:
        expected = "Complete" if phase == "Succeeded" else "Failed"
        if signals & ({"FailureTarget", "Failed"} if expected == "Complete" else {"SuccessCriteriaMet", "Complete"}):
            review.blocked.add("job-condition")
        elif expected not in signals:
            review.missing.add("job-condition")


def inspect_jobs(profile, pods, active_job, finished_job):
    """Compare Job observations to the single-attempt limits in ClusterExecutor._gpu_start_blocker."""
    review = Review()
    budgets = profile.policy["budgets"]
    deadline = profile.wall_seconds + budgets["startup_seconds"] + budgets["termination_seconds"]
    versions = []
    for job, pod, label in zip((active_job, finished_job), pods, ("active-job", "finished-job"), strict=True):
        if job is None:
            review.missing.add(label)
            continue
        try:
            review.require(job, "apiVersion", "batch/v1", "job-identity")
            review.require(job, "kind", "Job", "job-identity")
            meta, spec = job.get("metadata", {}), job.get("spec", {})
            owner = _owner(pod["metadata"])
            for field in ("name", "uid"):
                review.same(meta, owner, field, "job-identity")
            review.same(meta, pod["metadata"], "namespace", "job-identity")
            version = meta.get("resourceVersion")
            if not isinstance(version, str) or not version:
                review.missing.add("job-version")
            else:
                versions.append(version)
            template = spec.get("template", {})
            for record in (meta, template.get("metadata", {})):
                if not all(_binding(record)) or not all(_binding(pod["metadata"])):
                    review.missing.add("job-request")
                elif _binding(record) != _binding(pod["metadata"]):
                    review.blocked.add("job-request")
            if (meta.get("deletionTimestamp") or spec.get("suspend", False) is not False
                    or spec.get("completionMode", "NonIndexed") != "NonIndexed"
                    or spec.get("podFailurePolicy") is not None):
                review.blocked.add("job-policy")
            for field, value in (("parallelism", 1), ("completions", 1), ("backoffLimit", 0),
                                 ("activeDeadlineSeconds", deadline)):
                review.require(spec, field, value, "job-policy")
            _template(review, profile, template, pod, owner.get("name"))
            _status(review, job.get("status", {}), pod)
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            review.blocked.add("malformed-job")
    if len(versions) == 2 and versions[0] == versions[1]:
        review.blocked.add("job-version")
    return review.report()
