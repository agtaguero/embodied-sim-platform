"""Read-only checks for the private channel of a paired GPU trial. No credentials or client."""

import re
from types import SimpleNamespace

from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
from local_platform.cluster_execution.configuration import ClusterConfiguration
from local_platform.cluster_execution.executor import ClusterExecutor, _resources
from local_platform.cluster_execution.gpu_placement import exclusive_gpu_slots, physical_gpu_slots
from local_platform.cluster_execution.models import AttemptFenced, canonical_json, resource_quantity
from local_platform.cluster_execution.profile_v2 import peer_role
from local_platform.native.evaluation_warmup import ADAPTERS


class OfflineRenderer(ClusterExecutor):
    """Only use the manifest renderer and pure Pod comparison, with no cluster or database."""

    def __init__(self, config, *, object_ca=None, expected=None, node_bindings=None):
        self.configuration = config
        self.store = SimpleNamespace(manifest=lambda _: expected, gpu_node_bindings=lambda _: node_bindings)
        self.object_ca_config_map = object_ca


def _pod_specification(profile, *, warmup=None, site=None):
    """Use only the frozen profile and verified configuration, never the observed Pod."""
    config = site or ClusterConfiguration("offline", "https://controller.invalid/internal/v1", {profile.id: profile}, (),
                                         artifact_backend="s3", token_path=None, ca_path=None,
                                         evaluation_warmup_seconds=warmup or {})

    # _manifest selects the peer command by presence of the warmup key.
    # With no site evidence we can check this shape without inventing a timeout.
    invocation = {}
    if warmup is not None:
        invocation["warmup"] = {"idle_seconds": warmup[profile.id]} if warmup else {}
    # The renderer enables a published replica only for fixed areas present in the request.
    # Use the registered references only. The separate frozen-request check verifies object inventories.
    payload = {"schema": OBJECT_SCHEMA, "invocation": invocation}
    for area in ("source", "model"):
        binding = getattr(profile, area + "_artifact")
        if binding:
            payload[area + "_inputs"] = binding
    envelope = {"profile_snapshot": profile.snapshot(), "profile_sha256": profile.sha256,
                "requirements": profile.resources.to_dict(), "callback_url": config.callback_url,
                "image_digest": profile.image, "payload": payload}
    job = OfflineRenderer(config)._manifest({"attempt_id": "offline", "job_name": "offline", "request_sha256": "0" * 64,
                                "envelope": envelope})
    return job["spec"]["template"]["spec"]


def projected_devices(profile, probe, plans, *, business=None, site=None):
    """Verify the rendered business devices, plus a separate probe only for an exclusive projection."""
    if business is None:
        business = _pod_specification(profile, site=site)
    mode = "execution.sim-platform.io/gpu-sharing"
    gpu = profile.gpu_class
    if business["nodeSelector"].get(mode) != gpu.sharing or gpu.paired_time_slicing != (probe is None):
        raise ValueError("Expected the frozen business pool and a probe only for an exclusive projection")
    specs = [(business, gpu.resource_name)]
    if probe is not None:
        if probe["nodeSelector"].get(mode) != "paired-time-slicing" or probe.get("initContainers"):
            raise ValueError("Expected separate exclusive business and shared probe pools")
        specs.append((probe, "nvidia.com/gpu.shared"))
    init, = business["initContainers"]
    expected = _resources(profile.resources.to_dict(), gpu_resource=None)
    try:
        ClusterExecutor._validate_resources(init["resources"], expected)
        for spec, resource in specs:
            containers = {c["name"]: c for c in spec["containers"]}
            if (len(spec["containers"]) != 2 or set(containers) != plans.keys()
                    or spec.get("resourceClaims") or spec.get("resources")):
                raise ValueError("Require two budgeted consumers without additional device claims")
            for name, (image, demand) in plans.items():
                resources = _resources(demand, gpu_resource=resource)
                if resources["requests"].get(resource) != "1" or containers[name]["image"] != image:
                    raise ValueError("Expected the frozen worker and peer images with one GPU each")
                ClusterExecutor._validate_resources(containers[name]["resources"], resources)
    except AttemptFenced as exc:
        raise ValueError("Pod requests differ from the frozen pair reservation") from exc
    if gpu.paired_time_slicing:
        return dict(physical_cards_per_job=physical_gpu_slots(profile), shared_units={name: 1 for name in plans},
                    init_gpu_units=0)
    return dict(production_exclusive_slots=exclusive_gpu_slots(profile), physical_cards_per_trial=1,
                trial_shared_units={name: 1 for name in plans}, init_gpu_units=0)


def _overlaps(path, root):
    return path == root or path.startswith(root + "/") or root.startswith(path.rstrip("/") + "/")


def _replica_bindings(spec):
    """Compare only the registered input volume contract in a standalone trial observation."""
    names = {"execution-inputs", "published-source", "published-model"}
    controls = {"SIM_PLATFORM_INPUT_ROOT", "SIM_PLATFORM_RUNTIME_ROOT",
                "SIM_PLATFORM_EVALUATION_INPUT_SEALS", "SIM_PLATFORM_VERIFY_MOUNTED_MODEL"}
    volumes, containers = [], {}
    for volume in spec.get("volumes", []):
        if volume["name"] not in names:
            continue
        if volume["name"] == "execution-inputs" and "emptyDir" in volume:
            scratch = volume["emptyDir"]
            volume = dict(volume, emptyDir={"medium": "", **scratch,
                                            "sizeLimit": str(resource_quantity(scratch["sizeLimit"]))})
        volumes.append(volume)
    for container in (*spec["initContainers"], *spec["containers"]):
        entries = container.get("volumeMounts", [])
        roots = [m["mountPath"] for m in entries if m["name"] in names]
        # The API can omit false readOnly and materialize default propagation.
        mounts = [{"readOnly": False, "mountPropagation": "None", "subPathExpr": "", "subPath": "", **m}
                  for m in entries if m["name"] in names or any(_overlaps(m["mountPath"], root) for root in roots)]
        env = [e for e in container.get("env", []) if e["name"] in controls]
        containers[container["name"]] = (mounts, env)
    return canonical_json((volumes, containers))


def _peer_vector(spec, role):
    peer, = [row for row in spec["containers"] if row["name"] == role]
    return peer["command"], peer.get("args", [])


class PeerLaunch:
    """Independent allowed commands and, where known, the intended invocation."""

    def __init__(self, profile, values, expected, *, site=None):
        if expected is not None and (type(expected) is not int or not 0 <= expected <= 3600):
            raise ValueError("Use zero for an ordinary trial or 1..3600 frozen warmup idle seconds")
        topology = profile.policy["topology"]
        self.role = peer_role(topology)
        spec = _pod_specification(profile, site=site)
        self.vectors = {False: _peer_vector(spec, self.role)}
        self.replica = (_replica_bindings(spec) if site and profile.id in site.evaluation_input_replicas else None)
        self.expected = None if expected is None else bool(expected)
        self.unknown_site = values is None and topology["adapter"] in ADAPTERS and "service.native" in profile.handlers
        settings = values["clusterConfiguration"].get("evaluation_warmup_seconds", {}) if values is not None else {}
        self.invalid = not isinstance(settings, dict)
        if self.invalid:
            return
        if self.unknown_site:
            warmup = _pod_specification(profile, warmup={profile.id: expected} if expected else {})
            self.vectors[True] = _peer_vector(warmup, self.role)
            return
        if profile.id in settings:
            try:
                # Let the site's normal configuration validator enforce adapter, handler and timeout limits.
                warmup = _pod_specification(profile, warmup={profile.id: settings[profile.id]}, site=site)
                self.vectors[True] = _peer_vector(warmup, self.role)
            except ValueError:
                self.invalid = True
        if expected and expected != settings.get(profile.id):
            self.invalid = True

    def check(self, review, spec):
        if self.replica is not None and _replica_bindings(spec) != self.replica:
            review.blocked.add("evaluation-replica")
        if self.invalid:
            review.blocked.add("warmup")
        if self.unknown_site and self.expected is not False:
            review.missing.add("warmup-configuration")
        if self.expected is None and True in self.vectors:
            review.missing.add("expected-warmup-seconds")
        modes = set()
        for container in (*spec["containers"], *spec["initContainers"]):
            marks = [e for e in container.get("env", []) if e["name"] == "SIM_PLATFORM_EVALUATION_WARMUP"]
            if container["name"] == "stage-inputs":
                if marks:
                    review.blocked.add("warmup")
                continue
            if "env" not in container:
                review.missing.add("warmup")
                continue
            if marks and (len(marks) != 1 or marks[0].get("value") != "1" or "valueFrom" in marks[0]):
                review.blocked.add("warmup")
            modes.add(bool(marks))
        review.modes.update(modes)
        if (len(review.modes) > 1 or (self.expected is not None and modes - {self.expected})
                or (True in modes and True not in self.vectors)):
            review.blocked.add("warmup")
        peer = review.one(spec["containers"], self.role, "entrypoint")
        if peer is None:
            return
        if self.expected is not None:
            modes = {self.expected}
        # Even if the environment or command is missing, supplied fields
        # must agree with at least one independently rendered invocation.
        command = peer.get("command")
        if "command" not in peer:
            review.missing.add("entrypoint")
        candidates = modes & self.vectors.keys() or self.vectors.keys()
        if not any(("command" not in peer or command == self.vectors[k][0])
                   and peer.get("args", []) == self.vectors[k][1] for k in candidates):
            review.blocked.add("entrypoint")


class Review:
    """Collect independent omissions and contradictions without copying evidence into the report."""

    def __init__(self, launch):
        self.launch = launch
        self.modes = set()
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
        if other is not mount and path and _overlaps(path, root):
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
    review.launch.check(review, spec)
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
        if container["name"] != review.launch.role and container.get("args", []) != []:
            review.blocked.add("entrypoint")
        if container["name"] == "worker":
            review.require(container, "command", list(profile.command), "entrypoint")
        elif container["name"] == "stage-inputs" and staging is not None:
            python = "python" if staging else profile.command[0]
            command = [python, "-m", "local_platform.cluster_execution.artifact_store.worker_io"]
            review.require(container, "command", command, "entrypoint")
        elif container["name"] == "stage-inputs":
            command = container.get("command")
            if not command:
                review.missing.add("entrypoint")
            elif not isinstance(command, list) or len(command) < 2 or any(not isinstance(v, str) or not v for v in command):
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
    review.launch.check(review, actual)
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


def _status(review, status, pod, *, deleting):
    phase = pod["status"]["phase"]
    running = phase == "Running"
    if deleting:
        # A foreground delete can retain pre-cancellation counters. They can
        # describe at most one Pod and never override either container's exit.
        counts = [status.get(key, 0) for key in ("active", "terminating", "failed", "succeeded")]
        other = "succeeded" if phase == "Failed" else "failed"
        if (any(type(n) is not int or n < 0 for n in counts) or sum(counts) > 1 or status.get(other)):
            review.blocked.add("job-counts")
    else:
        for key, target in (("active", running), ("succeeded", phase == "Succeeded"),
                            ("failed", phase == "Failed"), ("terminating", False)):
            if target or key in status:  # Zero-valued Job counters are normally omitted.
                review.require(status, key, int(target), "job-counts")
    active = status.get("active", 0) if deleting else int(running)
    if "ready" in status and (type(status["ready"]) is not int or not 0 <= status["ready"] <= active):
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
        elif not deleting and expected not in signals:
            review.missing.add("job-condition")


def inspect_jobs(profile, pods, active_job, finished_job, launch, *, cancelled=False):
    """Compare Job observations to the single-attempt limits in ClusterExecutor._gpu_start_blocker."""
    review = Review(launch)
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
            deleting = cancelled and label == "finished-job"
            if deleting:
                finalizers = meta.get("finalizers", [])
                if not isinstance(finalizers, list):
                    review.blocked.add("foreground-deletion")
                elif "foregroundDeletion" not in finalizers:
                    review.missing.add("foreground-deletion")
            if (bool(meta.get("deletionTimestamp")) != deleting or spec.get("suspend", False) is not False
                    or spec.get("completionMode", "NonIndexed") != "NonIndexed"
                    or spec.get("podFailurePolicy") is not None):
                review.blocked.add("job-policy")
            for field, value in (("parallelism", 1), ("completions", 1), ("backoffLimit", 0),
                                 ("activeDeadlineSeconds", deadline)):
                review.require(spec, field, value, "job-policy")
            _template(review, profile, template, pod, owner.get("name"))
            _status(review, job.get("status", {}), pod, deleting=deleting)
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            review.blocked.add("malformed-job")
    if len(versions) == 2 and versions[0] == versions[1]:
        review.blocked.add("job-version")
    return review.report()
