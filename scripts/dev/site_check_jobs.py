"""Compare a live qualification Job and every successful Pod with their reviewed draft."""

from copy import deepcopy
from pathlib import Path
import sys

if __package__:
    from . import plan_cpu_checks as checks, release_site, site_build_evidence as evidence
else:
    import plan_cpu_checks as checks
    import release_site
    import site_build_evidence as evidence
    root = str(Path(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)

from local_platform.cluster_execution.models import resource_quantity


def _quantity(value):
    return format(resource_quantity(value).normalize(), "f")


def _resources(resources):
    limits = resources.setdefault("limits", {})
    requests = resources.setdefault("requests", {})
    # Unless explicitly specified, Kubernetes copies the limit to the request.
    for key, value in limits.items():
        requests.setdefault(key, value)
    for amounts in (requests, limits):
        for key, value in amounts.items():
            amounts[key] = _quantity(value)


def _container(container):
    container.setdefault("imagePullPolicy", "IfNotPresent")
    container.setdefault("terminationMessagePath", "/dev/termination-log")
    container.setdefault("terminationMessagePolicy", "File")
    for key in ("args", "command", "volumeMounts", "env", "ports"):
        container.setdefault(key, [])
    _resources(container.setdefault("resources", {}))
    for port in container["ports"]:
        port.setdefault("protocol", "TCP")
    for env in container["env"]:
        if "valueFrom" not in env:
            env.setdefault("value", "")
        elif "fieldRef" in env["valueFrom"]:
            env["valueFrom"]["fieldRef"].setdefault("apiVersion", "v1")
    for mount in container["volumeMounts"]:
        mount.setdefault("readOnly", False)
        mount.setdefault("mountPropagation", "None")
        mount.setdefault("subPath", "")
        mount.setdefault("subPathExpr", "")
    for key in ("livenessProbe", "readinessProbe", "startupProbe"):
        if key in container:
            probe = container[key]
            if "httpGet" in probe:
                probe["httpGet"].setdefault("scheme", "HTTP")
                probe["httpGet"].setdefault("path", "/")
            for field, default in (("timeoutSeconds", 1), ("periodSeconds", 10),
                                   ("successThreshold", 1), ("failureThreshold", 3)):
                probe.setdefault(field, default)


def _pod(spec, *, admitted=None):
    spec = deepcopy(spec)
    volumes = spec.setdefault("volumes", [])
    containers = [*spec["containers"], *spec.setdefault("initContainers", [])]
    if admitted is not None:
        # Only a scheduled Pod may acquire a node, eviction tolerations or the standard token projection.
        if "nodeName" not in admitted:
            spec.pop("nodeName", None)
        if admitted.get("priorityClassName") and "priority" not in admitted:
            spec.pop("priority", None)
        if (volumes and admitted.get("automountServiceAccountToken", True) is True
                and len(volumes) == len(admitted.get("volumes", [])) + 1):
            release_site.remove_service_account_mount(spec, containers)
        for key in ("node.kubernetes.io/not-ready", "node.kubernetes.io/unreachable"):
            rule = dict(key=key, effect="NoExecute", operator="Exists", tolerationSeconds=300)
            if rule in spec.get("tolerations", []) and rule not in admitted.get("tolerations", []):
                spec["tolerations"].remove(rule)
    spec.setdefault("tolerations", [])
    spec.setdefault("securityContext", {})
    spec.setdefault("dnsPolicy", "ClusterFirst")
    spec.setdefault("schedulerName", "default-scheduler")
    spec.setdefault("serviceAccountName", spec.get("serviceAccount", "default"))
    spec.setdefault("serviceAccount", spec["serviceAccountName"])
    spec.setdefault("terminationGracePeriodSeconds", 30)
    spec.setdefault("priority", 0)
    spec.setdefault("enableServiceLinks", True)
    spec.setdefault("preemptionPolicy", "PreemptLowerPriority")
    for field in ("hostPID", "hostIPC", "hostNetwork", "shareProcessNamespace"):
        spec.setdefault(field, False)
    if "resources" in spec:
        _resources(spec["resources"])
    for container in containers:
        _container(container)
    for volume in volumes:
        for key in ("secret", "projected", "downwardAPI", "configMap"):
            if key in volume:
                volume[key].setdefault("defaultMode", 420)
        if "persistentVolumeClaim" in volume:
            volume["persistentVolumeClaim"].setdefault("readOnly", False)
        if "sizeLimit" in volume.get("emptyDir", {}):
            scratch = volume["emptyDir"]
            scratch["sizeLimit"] = _quantity(scratch["sizeLimit"])
        if "ephemeral" in volume:
            claim = volume["ephemeral"]["volumeClaimTemplate"]["spec"]
            claim.setdefault("volumeMode", "Filesystem")
            _resources(claim["resources"])
    return spec


def _settings(job):
    settings = {k: v for k, v in job["spec"].items() if k != "template"}
    if "selector" in settings:
        uid = job["metadata"]["uid"]
        evidence._same(settings.pop("selector"), {"matchLabels": {"batch.kubernetes.io/controller-uid": uid}},
                       "generated Job selector")
    if "parallelism" not in settings:
        settings.setdefault("completions", 1)
    settings.setdefault("parallelism", 1)
    settings.setdefault("manualSelector", False)
    settings.setdefault("completionMode", "NonIndexed")
    settings.setdefault("suspend", False)
    settings.setdefault("backoffLimit", 2147483647 if "backoffLimitPerIndex" in settings else 6)
    settings.setdefault("podReplacementPolicy", "Failed" if "podFailurePolicy" in settings else "TerminatingOrFailed")
    return settings


def _metadata(observed, expected):
    for field in ("labels", "annotations"):
        for key, value in expected["metadata"].get(field, {}).items():
            if observed["metadata"].get(field, {}).get(key) != value:
                raise ValueError("Qualification metadata differs from the reviewed Job")


def _statuses(pod, target, config):
    status = pod["status"]
    if status.get("ephemeralContainerStatuses"):
        raise ValueError("Unexpected ephemeral qualification container")
    for field in ("containers", "initContainers"):
        group = pod["spec"].get(field, [])
        rows = status.get("containerStatuses" if field == "containers" else "initContainerStatuses", [])
        by_name = {row["name"]: row for row in rows}
        if len(group) != len(rows) or by_name.keys() != {c["name"] for c in group}:
            raise ValueError("Incomplete qualification container statuses")
        for container in group:
            row = by_name[container["name"]]
            code = row.get("state", {}).get("terminated", {}).get("exitCode")
            if type(code) is not int or code != 0:
                raise ValueError("Unsuccessful qualification container")
            ref = container["image"]
            # Only the candidate has a verified configuration ID. For auxiliary images require
            # the pinned digest itself; an unknown bare ID cannot establish its provenance.
            checks._image_id(row["imageID"], ref, config if ref == target else ref.split("@")[1])


def verify(expected, job, listing, config):
    """The publisher already checked completion, ownership, requested command and candidate digest."""
    if (job.get("apiVersion") != "batch/v1" or listing.get("apiVersion") != "v1"
            or listing.get("kind") not in {"List", "PodList"}
            or any(listing.get("metadata", {}).get(k) for k in ("continue", "remainingItemCount"))
            or job["spec"].get("suspend") or job["status"].get("terminating")):
        raise ValueError("Expected complete qualification Job and Pod observations")
    _metadata(job, expected)
    evidence._same(_settings(job), _settings(expected), "reviewed Job settings")
    template = expected["spec"]["template"]
    spec = template["spec"]
    target = expected["metadata"]["annotations"][checks.CONTAINER]
    image = next(c["image"] for c in spec["containers"] if c["name"] == target)
    planned = _pod(spec)
    observed = job["spec"]["template"]
    _metadata(observed, template)
    evidence._same(_pod(observed["spec"]), planned, "reviewed Job template")
    for pod in listing["items"]:
        if pod.get("status", {}).get("phase") != "Succeeded":
            continue
        if pod.get("kind") != "Pod" or pod.get("apiVersion") != "v1":
            raise ValueError("Expected a successful Kubernetes Pod")
        _metadata(pod, template)
        evidence._same(_pod(pod["spec"], admitted=spec), planned, "successful qualification Pod")
        _statuses(pod, image, config)
