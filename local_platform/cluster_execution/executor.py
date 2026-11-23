"""Real Kubernetes Job lifecycle, authenticated worker fencing and reclamation."""
from __future__ import annotations

import base64
from decimal import Decimal
import json
from pathlib import PurePosixPath
import re
import threading
import time

from local_platform.execution_capacity.resources import Resources
from .kubernetes import KubernetesClient, KubernetesTransportUnavailable
from .models import (JOB_FINALIZER, POD_FINALIZER, AttemptConflict, AttemptFenced,
                     ClusterUnavailable, canonical_json)
from .store import AttemptStore


def _quantity(value):
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([a-zA-Z]*)", str(value))
    if not match:
        raise ValueError("Unsupported Kubernetes resource quantity")
    number, suffix = Decimal(match[1]), match[2]
    factors = {"": 1, "m": Decimal(".001"), "k": 1000, "K": 1000, "M": 1000**2,
               "G": 1000**3, "T": 1000**4, "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4}
    if suffix not in factors:
        raise ValueError("Unsupported Kubernetes resource quantity suffix")
    return number * factors[suffix]


def _contains(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and _contains(actual[key], value)
                                                for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _contains(left, right) for left, right in zip(actual, expected))
    return actual == expected


def _resources(envelope):
    request = Resources.from_dict(envelope["requirements"])
    value = {"cpu": str(request.cpu_slots), "memory": f"{request.memory_mib}Mi",
             "ephemeral-storage": f"{request.ephemeral_storage_mib}Mi"}
    if request.gpu_count:
        value["nvidia.com/gpu"] = str(request.gpu_count)
    return {"requests": dict(value), "limits": dict(value)}


class ClusterExecutor:
    def __init__(self, store: AttemptStore, client: KubernetesClient, configuration):
        if client.namespace != configuration.namespace:
            raise ValueError("Kubernetes client and execution configuration namespaces differ")
        self.store, self.client, self.configuration = store, client, configuration
        self.lock = threading.RLock()

    @classmethod
    def from_configuration(cls, directory, configuration):
        store = AttemptStore.from_environment(directory, startup_seconds=configuration.startup_seconds)
        try:
            return cls(store, KubernetesClient.from_configuration(configuration), configuration)
        except BaseException:
            store.close()
            raise

    def close(self):
        """Stop observing; durable remote attempts are preserved across restarts."""
        self.client.close()
        self.store.close()

    def _profile(self, profile_id):
        try:
            return self.configuration.profiles[profile_id]
        except KeyError as exc:
            raise ValueError("Execution profile is not in the administrator's trusted registry") from exc

    def resolve_profile(self, route, handler):
        profile_id = self.configuration.routes.get(route, self.configuration.routes.get(handler))
        if profile_id is not None:
            profile = self._profile(profile_id)
            if handler not in profile.handlers:
                raise ValueError("Configured execution route does not authorize this handler")
            return profile
        matches = [profile for profile in self.configuration.profiles.values() if handler in profile.handlers]
        if len(matches) != 1:
            raise ValueError("Execution route requires an unambiguous trusted profile mapping")
        return matches[0]

    def _attempt_profile(self, attempt):
        profile = self._profile(attempt["envelope"]["profile_id"])
        if profile.sha256 != attempt["envelope"]["profile_sha256"]:
            raise AttemptFenced("Frozen execution profile changed; this attempt cannot start")
        return profile

    @staticmethod
    def _labels(attempt):
        return {"execution.sim-platform.io/attempt": attempt["attempt_id"]}

    @staticmethod
    def _selector(attempt):
        return "execution.sim-platform.io/attempt=" + attempt["attempt_id"]

    @staticmethod
    def _names(attempt):
        return attempt["job_name"] + "-token", attempt["job_name"] + "-request"

    def _metadata(self, attempt, name):
        return {"name": name, "namespace": self.configuration.namespace,
                "labels": {**self.configuration.labels, **self._labels(attempt)},
                "annotations": {"execution.sim-platform.io/request-sha256": attempt["request_sha256"]}}

    def _manifest(self, attempt):
        frozen = self.store.manifest(attempt["attempt_id"])
        if frozen is not None:
            return frozen
        profile, envelope = self._attempt_profile(attempt), attempt["envelope"]
        secret_name, config_name = self._names(attempt)
        config = self.configuration
        requirements = Resources.from_dict(envelope["requirements"])
        mounts, volume_specs = [], []
        output_volume = next(volume for volume in config.volumes if not volume.read_only)
        output_relative_root = config.output_root.removeprefix(output_volume.mount_path).lstrip("/")
        output_subpath = "/".join(part for part in (
            output_volume.sub_path, output_relative_root, "attempts", attempt["attempt_id"]) if part)
        input_subdirectory = envelope["payload"].get("input_subdirectory")
        if input_subdirectory is not None:
            path = PurePosixPath(input_subdirectory)
            if (not isinstance(input_subdirectory, str) or not input_subdirectory or path.is_absolute()
                    or ".." in path.parts or str(path) != input_subdirectory or input_subdirectory == "."):
                raise ValueError("Input bundle requires a canonical private relative directory")
        input_mounted = False
        for volume in config.volumes:
            mount = {"name": volume.name, "mountPath": volume.mount_path, "readOnly": volume.read_only}
            subpath = volume.sub_path
            if not volume.read_only:
                subpath = output_subpath
                mount["mountPath"] = config.output_root
            elif config.input_root == volume.mount_path or config.input_root.startswith(volume.mount_path + "/"):
                if input_subdirectory is None:
                    continue
                relative_root = config.input_root.removeprefix(volume.mount_path).lstrip("/")
                subpath = "/".join(part for part in (subpath, relative_root, input_subdirectory) if part)
                mount["mountPath"] = config.input_root + "/" + input_subdirectory
                input_mounted = True
            if subpath:
                mount["subPath"] = subpath
            mounts.append(mount)
            volume_specs.append({"name": volume.name, "persistentVolumeClaim": {
                "claimName": volume.claim_name, "readOnly": volume.read_only}})
        if input_subdirectory is not None and not input_mounted:
            raise ValueError("Input bundle has no configured read-only PVC mapping")
        if not input_mounted:
            mounts.append({"name": "execution-empty-input", "mountPath": config.input_root, "readOnly": True})
            volume_specs.append({"name": "execution-empty-input", "emptyDir": {"sizeLimit": "1Mi"}})
        mounts.extend(({"name": "execution-request", "mountPath": "/var/run/sim-platform", "readOnly": True},
                       {"name": "execution-scratch", "mountPath": "/tmp"}))
        environment = [{"name": "SIM_PLATFORM_JOB_ENVELOPE_PATH", "value": "/var/run/sim-platform/envelope.json"},
            {"name": "SIM_PLATFORM_WORKER_TOKEN", "valueFrom": {"secretKeyRef": {"name": secret_name, "key": "token"}}},
            {"name": "SIM_PLATFORM_POD_UID", "valueFrom": {"fieldRef": {"fieldPath": "metadata.uid"}}},
            {"name": "SIM_PLATFORM_INPUT_ROOT", "value": config.input_root},
            {"name": "SIM_PLATFORM_OUTPUT_ROOT", "value": config.output_root},
            {"name": "SIM_PLATFORM_RUNTIME_ROOT", "value": config.runtime_root},
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
            {"name": "PYTHONUNBUFFERED", "value": "1"}]
        if requirements.gpu_count:
            environment.append({"name": "NVIDIA_DRIVER_CAPABILITIES", "value": "compute,utility,graphics,display"})
        else:
            environment.extend(({"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"},
                                {"name": "CUDA_VISIBLE_DEVICES", "value": ""}))
        pod_spec = {"restartPolicy": "Never", "automountServiceAccountToken": False,
            "serviceAccountName": profile.service_account, "terminationGracePeriodSeconds": config.termination_seconds,
            "containers": [{"name": "worker", "image": profile.image, "imagePullPolicy": "IfNotPresent",
                "terminationMessagePolicy": "FallbackToLogsOnError",
                "command": list(profile.command), "env": environment, "resources": _resources(envelope),
                "volumeMounts": mounts, "securityContext": {"allowPrivilegeEscalation": False,
                    "capabilities": {"drop": ["ALL"]}}}],
            "volumes": volume_specs
                + [{"name": "execution-request", "configMap": {"name": config_name}},
                   {"name": "execution-scratch", "emptyDir": {"sizeLimit": f"{requirements.ephemeral_storage_mib}Mi"}}]}
        # The fixed initializer alone sees the PVC base. The task worker only
        # receives its own attempt directory, including during network failure.
        init_resources = _resources(envelope)
        for values in init_resources.values():
            values.pop("nvidia.com/gpu", None)
        initializer = ("from pathlib import Path; import os; "
                       "p=Path('/attempt-volume')/" + repr(output_subpath) + "; "
                       "p.mkdir(parents=True,exist_ok=True,mode=0o700); "
                       "assert not p.is_symlink() and p.resolve()==p; os.chmod(p,0o700)")
        pod_spec["initContainers"] = [{"name": "prepare-attempt-output", "image": profile.image,
            "terminationMessagePolicy": "FallbackToLogsOnError",
            "imagePullPolicy": "IfNotPresent", "command": [profile.command[0], "-c", initializer],
            "resources": init_resources, "env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"},
                                                   {"name": "CUDA_VISIBLE_DEVICES", "value": ""}],
            "volumeMounts": [{"name": output_volume.name, "mountPath": "/attempt-volume"}],
            "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}]
        if profile.gpu_class:
            pod_spec["nodeSelector"] = dict(profile.gpu_class.node_selector)
        security = {key: value for key, value in (("runAsUser", profile.run_as_user),
                    ("runAsGroup", profile.run_as_group), ("fsGroup", profile.fs_group)) if value is not None}
        if security:
            pod_spec["securityContext"] = security
        metadata = self._metadata(attempt, attempt["job_name"])
        metadata["finalizers"] = [JOB_FINALIZER]
        return {"apiVersion": "batch/v1", "kind": "Job", "metadata": metadata,
            "spec": {"parallelism": 1, "completions": 1, "backoffLimit": 0,
                     "activeDeadlineSeconds": profile.wall_seconds + config.startup_seconds,
                     "template": {"metadata": {"labels": metadata["labels"], "annotations": metadata["annotations"],
                                                "finalizers": [POD_FINALIZER]}, "spec": pod_spec}}}

    def _verify_object(self, attempt, document, name):
        metadata = document.get("metadata", {})
        if (metadata.get("name") != name or metadata.get("namespace") != self.configuration.namespace
                or not metadata.get("uid")
                or metadata.get("labels", {}).get("execution.sim-platform.io/attempt") != attempt["attempt_id"]
                or metadata.get("annotations", {}).get("execution.sim-platform.io/request-sha256") != attempt["request_sha256"]):
            raise AttemptFenced("Kubernetes object differs from its durable attempt identity")

    def _ensure_inputs(self, attempt):
        secret_name, config_name = self._names(attempt)
        token = base64.b64encode(self.store.worker_token(attempt["attempt_id"]).encode()).decode()
        secret = {"apiVersion": "v1", "kind": "Secret", "metadata": self._metadata(attempt, secret_name),
                  "type": "Opaque", "immutable": True, "data": {"token": token}}
        request = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": self._metadata(attempt, config_name),
                   "immutable": True, "data": {"envelope.json": canonical_json(attempt["envelope"]).decode()}}
        for manifest, create, get in ((secret, self.client.create_secret, self.client.get_secret),
                                      (request, self.client.create_config_map, self.client.get_config_map)):
            existing = get(manifest["metadata"]["name"])
            if existing is None:
                try:
                    existing = create(manifest)
                except AttemptConflict:
                    existing = get(manifest["metadata"]["name"])
            if existing is None:
                raise ClusterUnavailable("Kubernetes execution input creation could not be confirmed")
            self._verify_object(attempt, existing, manifest["metadata"]["name"])
            if existing.get("immutable") is not True or existing.get("data") != manifest["data"]:
                raise AttemptFenced("Kubernetes immutable request or worker credential changed")

    def _validate_gpu_nodes(self, profile):
        gpu = profile.gpu_class
        if gpu is None:
            return
        selector = ",".join(f"{key}={value}" for key, value in sorted(gpu.node_selector.items()))
        nodes = self.client.list_nodes(label_selector=selector)
        if not nodes:
            raise ClusterUnavailable("No nodes advertise the trusted exclusive GPU allocation class")
        for node in nodes:
            labels = node.get("metadata", {}).get("labels", {})
            try:
                physical = int(labels["nvidia.com/gpu.count"])
                exposed = int(node["status"]["capacity"][gpu.resource_name])
                memory = int(labels["nvidia.com/gpu.memory"])
                replicas = int(labels.get("nvidia.com/gpu.replicas", "1"))
            except (KeyError, TypeError, ValueError) as exc:
                raise ClusterUnavailable("GPU node lacks verified physical count and memory metadata") from exc
            if (any(labels.get(key) != value for key, value in gpu.node_selector.items())
                    or physical < 1 or exposed != physical or replicas != 1 or memory < gpu.memory_mib
                    or labels.get("nvidia.com/gpu.sharing-strategy") not in {None, "none", "exclusive"}
                    or labels.get("nvidia.com/mig.strategy") not in {None, "none"}):
                raise ClusterUnavailable("GPU class exposes shared, heterogeneous or insufficient devices")

    def frozen_request(self, *, handler, payload, profile_id):
        profile = self._profile(profile_id)
        if handler not in profile.handlers:
            raise ValueError("Handler is not authorized by the trusted execution profile")
        if handler == "service.model_qualification":
            payload = json.loads(canonical_json(payload))
            invocation = payload.get("invocation", {})
            if not isinstance(invocation, dict):
                raise ValueError("Model qualification requires an invocation object")
            settings = profile.qualification.get(invocation.get("kind"))
            if settings is None:
                raise ValueError("Model family has no administrator-owned qualification configuration")
            if "settings" in invocation and invocation["settings"] != settings:
                raise ValueError("Requests cannot replace image-owned model qualification settings")
            invocation["settings"] = settings
        if handler == "service.external_validation":
            payload = json.loads(canonical_json(payload))
            invocation = payload.get("invocation", {})
            if not isinstance(invocation, dict):
                raise ValueError("External validation requires an invocation object")
            settings = profile.external_host
            if settings is None:
                raise ValueError("External model host has no administrator-owned image configuration")
            if "settings" in invocation and invocation["settings"] != settings:
                raise ValueError("Requests cannot replace image-owned external model host settings")
            invocation["settings"] = settings
        if (handler in {"service.evaluation", "service.evaluation_preflight", "service.resource_evaluation",
                        "service.resource_evaluation_preflight"}
                and isinstance(payload, dict) and isinstance(payload.get("invocation"), dict)
                and "external_file" in payload["invocation"]):
            payload = json.loads(canonical_json(payload))
            invocation, settings = payload["invocation"], profile.external_host
            if settings is None:
                raise ValueError("Managed external evaluation requires administrator-owned host settings")
            if "external_settings" in invocation and invocation["external_settings"] != settings:
                raise ValueError("Requests cannot replace image-owned managed evaluation host settings")
            invocation["external_settings"] = settings
        return {"profile_id": profile.id, "profile_sha256": profile.sha256, "image_digest": profile.image,
                   "handler": handler, "payload": payload, "requirements": profile.resources.to_dict(),
                   "callback_url": self.configuration.callback_url.rstrip("/"), "deadline_seconds": profile.wall_seconds}

    def submit(self, scope, run_id, *, handler, payload, profile_id, retry=False):
        request = self.frozen_request(handler=handler, payload=payload, profile_id=profile_id)
        with self.lock:
            attempt = self.store.create(scope=scope, run_id=run_id, namespace=self.configuration.namespace,
                                        request=request, retry=retry)
            if attempt.get("historical_source_id"):
                return attempt
            return self.dispatch_attempt(attempt["attempt_id"])

    def dispatch_attempt(self, attempt_id):
        """Submit or read back the deterministic Job for an existing database attempt."""
        with self.lock:
            attempt = self.store.get(attempt_id)
            if attempt["cleanup_complete"] or attempt["state"] not in {"prepared", "submitting", "submitted"}:
                return attempt
            try:
                self.store.freeze_manifest(attempt["attempt_id"], self._manifest(attempt))
                self._validate_gpu_nodes(self._attempt_profile(attempt))
                attempt = self.store.submission_started(attempt["attempt_id"])
                self._ensure_inputs(attempt)
                job = self.client.get_job(attempt["job_name"])
                if job is None:
                    if attempt["job_uid"] is not None:
                        raise AttemptFenced("Existing Job disappeared; never recreate an accepted attempt")
                    try:
                        job = self.client.create_job(self._manifest(attempt))
                    except AttemptConflict:
                        job = self.client.get_job(attempt["job_name"])
                    except ClusterUnavailable:
                        # CREATE may have succeeded before its response was lost. Read back the
                        # deterministic name and verify ownership below before adopting its UID.
                        job = self.client.get_job(attempt["job_name"])
                        if job is None:
                            raise
                if job is None:
                    raise ClusterUnavailable("Kubernetes Job creation could not be confirmed")
                self._verify_object(attempt, job, attempt["job_name"])
                return self.store.bind_job(attempt["attempt_id"], job["metadata"]["uid"])
            except Exception as exc:
                self.store.note(attempt["attempt_id"], error=str(exc))
                raise

    def _owned_pods(self, attempt):
        pods = self.client.list_pods(label_selector=self._selector(attempt))
        result = []
        for pod in pods:
            owners = pod.get("metadata", {}).get("ownerReferences", [])
            if not any(owner.get("uid") == attempt["job_uid"] and owner.get("kind") == "Job"
                       and owner.get("controller") is True for owner in owners):
                raise AttemptFenced("Pod label matches an attempt but its Job ownership differs")
            self._verify_object(attempt, pod, pod["metadata"]["name"])
            result.append(pod)
        return result

    def _validate_pod_spec(self, attempt, pod):
        expected = self._manifest(attempt)["spec"]["template"]["spec"]
        actual = json.loads(json.dumps(pod.get("spec", {})))
        desired = json.loads(json.dumps(expected))
        # These Kubernetes fields specifically default to false/empty and use
        # omitempty serialization. Security fields have different defaults and
        # must remain explicit; never normalize allowPrivilegeEscalation.
        for volume in actual.get("volumes", []):
            if "persistentVolumeClaim" in volume:
                volume["persistentVolumeClaim"].setdefault("readOnly", False)
        for container in (*actual.get("containers", []), *actual.get("initContainers", [])):
            for mount in container.get("volumeMounts", []):
                mount.setdefault("readOnly", False)
            for variable in container.get("env", []):
                if "valueFrom" not in variable:
                    variable.setdefault("value", "")
        containers = actual.get("containers", [])
        if len(containers) != 1:
            raise AttemptFenced("Execution Pod must contain exactly its budgeted worker container")
        actual_resources = containers[0].pop("resources", {})
        expected_resources = desired["containers"][0].pop("resources")
        self._validate_resources(actual_resources, expected_resources)
        initializers = actual.get("initContainers", [])
        if len(initializers) != 1:
            raise AttemptFenced("Worker Pod changed its fixed output-directory initializer")
        self._validate_resources(initializers[0].pop("resources", {}), desired["initContainers"][0].pop("resources"))
        # Quantity serialization may normalize Mi to Gi without changing bounds.
        for volumes in (actual.get("volumes", []), desired["volumes"]):
            for volume in volumes:
                if "sizeLimit" in volume.get("emptyDir", {}):
                    volume["emptyDir"]["sizeLimit"] = str(_quantity(volume["emptyDir"]["sizeLimit"]))
        if not _contains(actual, desired):
            raise AttemptFenced("Worker Pod image, command, storage or device contract changed")
        if (actual.get("hostPID") or actual.get("hostIPC") or actual.get("hostNetwork")
                or actual.get("ephemeralContainers")):
            raise AttemptFenced("Worker Pod acquired unbudgeted containers or host namespaces")

    @staticmethod
    def _validate_resources(actual, expected):
        for kind in ("requests", "limits"):
            values = actual.get(kind, {})
            if set(values) != set(expected[kind]) or any(
                    _quantity(values[key]) != _quantity(value) for key, value in expected[kind].items()):
                raise AttemptFenced("Worker Pod resources differ from its complete frozen reservation")

    @staticmethod
    def _validate_evidence(attempt, evidence):
        if not isinstance(evidence, dict) or evidence.get("schema") != "sim-platform-bootstrap.v1":
            raise AttemptFenced("Worker supplied no current resource bootstrap evidence")
        requirements = Resources.from_dict(attempt["envelope"]["requirements"])
        def numeric(key):
            value = evidence.get(key)
            if type(value) not in {int, float} or not 0 < value < float("inf"):
                raise AttemptFenced("Worker resource bound is missing or non-finite: " + key)
            return value
        if (numeric("cpu_slots") < requirements.cpu_slots
                or not requirements.cpu_slots <= numeric("cpu_quota_slots") <= requirements.cpu_slots + .001
                or not requirements.memory_mib <= numeric("memory_limit_mib") <= requirements.memory_mib + 1):
            raise AttemptFenced("Worker cgroup CPU/RAM bounds differ from the reserved profile")
        if evidence.get("image_digest") != attempt["envelope"]["image_digest"]:
            raise AttemptFenced("Worker image identity differs from the frozen execution profile")
        devices, visible = evidence.get("gpu_devices"), evidence.get("cuda_visible_uuids")
        if not isinstance(devices, list) or not isinstance(visible, list) or len(devices) != requirements.gpu_count:
            raise AttemptFenced("Worker device count differs from its whole-GPU reservation")
        if not requirements.gpu_count:
            if visible:
                raise AttemptFenced("CPU worker unexpectedly exposes CUDA devices")
        else:
            device = devices[0]
            if (not isinstance(device, dict) or not isinstance(device.get("uuid"), str)
                    or not device["uuid"].startswith("GPU-") or visible != [device["uuid"]]
                    or any(type(device.get(key)) is not int or device[key] < requirements.gpu_memory_mib
                           for key in ("memory_total_mib", "memory_free_mib"))):
                raise AttemptFenced("Assigned GPU has insufficient VRAM or inconsistent visible identity")

    def start_worker(self, attempt_id, *, fencing_token, pod_uid, token, evidence):
        with self.lock:
            attempt = self.store.authenticate(attempt_id, fencing_token=fencing_token, token=token)
            job = self.client.get_job(attempt["job_name"])
            if job is None or job.get("metadata", {}).get("deletionTimestamp"):
                raise AttemptFenced("Worker Job is missing or terminating")
            self._verify_object(attempt, job, attempt["job_name"])
            attempt = self.store.bind_job(attempt_id, job["metadata"]["uid"])
            matches = [pod for pod in self._owned_pods(attempt) if pod["metadata"]["uid"] == pod_uid]
            if len(matches) != 1 or matches[0]["metadata"].get("deletionTimestamp"):
                raise AttemptFenced("Worker Pod UID is not a live child of this attempt")
            pod = matches[0]
            if (pod.get("status", {}).get("phase") not in {"Pending", "Running"}
                    or not pod.get("spec", {}).get("nodeName")):
                raise AttemptFenced("Only an assigned live Kubernetes Pod may start an execution attempt")
            # Container startup can reach this callback before the kubelet's
            # asynchronous Running status update. The assigned Pod UID, immutable
            # spec and measured cgroup bounds establish its startup authority.
            self._validate_pod_spec(attempt, pod)
            self._validate_gpu_nodes(self._attempt_profile(attempt))
            self._validate_evidence(attempt, evidence)
            self.store.observe_pod(attempt_id, pod)
            result = self.store.start_worker(attempt_id, fencing_token=fencing_token, pod_uid=pod_uid,
                                            token=token, evidence=evidence)
            return {**result, "accepted": True}

    def heartbeat(self, attempt_id, *, fencing_token, pod_uid, token, evidence=None):
        if isinstance(evidence, dict) and "qualification" in evidence:
            attempt = self.store.authenticate(attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token)
            proof = evidence["qualification"]
            if not isinstance(proof, dict) or set(proof) != {"model_id", "qualification_sha256"}:
                raise AttemptFenced("Invalid model qualification authorization request")
            self.store.verify_qualification(**proof, profile_sha256=attempt["envelope"]["profile_sha256"],
                                            image_digest=attempt["envelope"]["image_digest"])
        if isinstance(evidence, dict) and "external_validation" in evidence:
            attempt = self.store.authenticate(attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token)
            proof = evidence["external_validation"]
            if not isinstance(proof, dict) or set(proof) != {"model_id", "deployment_id", "proof_sha256"}:
                raise AttemptFenced("Invalid external validation authorization request")
            self.store.verify_external_validation(**proof, profile_sha256=attempt["envelope"]["profile_sha256"],
                                                  image_digest=attempt["envelope"]["image_digest"])
        value = self.store.heartbeat(attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token, evidence=evidence)
        return {**value, "accepted": True, "cancelled": value["cancel_requested"]}

    def publish(self, attempt_id, *, fencing_token, pod_uid, token, result):
        value = self.store.publish(attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token, result=result)
        return {**value, "accepted": True}

    def cancel(self, attempt_id):
        with self.lock:
            attempt = self.store.cancel(attempt_id)
            if attempt["state"] != "cancelling":
                return attempt
            job = self.client.get_job(attempt["job_name"])
            if job is not None:
                self._verify_object(attempt, job, attempt["job_name"])
                attempt = self.store.bind_job(attempt_id, job["metadata"]["uid"])
                self.client.delete_job(attempt["job_name"], uid=attempt["job_uid"],
                                       grace_seconds=self.configuration.termination_seconds)
            # DELETE only requests reclamation; never marks it complete.
            return self.store.get(attempt_id)

    def _remove_finalizer(self, kind, document, finalizer):
        metadata = document["metadata"]
        finalizers = metadata.get("finalizers", [])
        if finalizer in finalizers:
            patch = self.client.patch_pod if kind == "pod" else self.client.patch_job
            patch(metadata["name"], uid=metadata["uid"], resource_version=metadata["resourceVersion"],
                  changes={"metadata": {"finalizers": [value for value in finalizers if value != finalizer]}})

    @staticmethod
    def _pending_reason(pod):
        status = pod.get("status", {})
        reasons = [condition.get("message") or condition.get("reason") for condition in status.get("conditions", [])
                   if condition.get("status") == "False"]
        reasons.extend(item.get("state", {}).get("waiting", {}).get("reason") for item in status.get("containerStatuses", []))
        return "; ".join(str(value) for value in reasons if value) or status.get("reason") or status.get("phase", "Unknown")

    def _cleanup_objects(self, attempt, job, *, defer_gc_transport_errors):
        try:
            if job is not None:
                self._remove_finalizer("job", job, JOB_FINALIZER)
                self.client.delete_job(attempt["job_name"], uid=attempt["job_uid"],
                                       grace_seconds=self.configuration.termination_seconds)
            self._cleanup_inputs(attempt)
        except KubernetesTransportUnavailable as exc:
            if not defer_gc_transport_errors:
                raise
            # Completed GC can still leave a terminating Job visible on a reread.
            # Keep only outstanding collections on the background retry ledger.
            if not attempt["objects_cleaned"]:
                self.store.note(attempt["attempt_id"], pending_reason=f"Object cleanup pending: {exc}")

    def _cleanup_inputs(self, attempt):
        secret_name, config_name = self._names(attempt)
        for name, get, delete in ((secret_name, self.client.get_secret, self.client.delete_secret),
                                  (config_name, self.client.get_config_map, self.client.delete_config_map)):
            document = get(name)
            if document is not None:
                self._verify_object(attempt, document, name)
                delete(name, uid=document["metadata"]["uid"])
        self.store.mark_objects_cleaned(attempt["attempt_id"])

    def reconcile(self, attempt_id, *, defer_gc_transport_errors=False):
        with self.lock:
            attempt = self.store.get(attempt_id)
            if attempt["state"] == "cancelling" and attempt["submitted_at"] is None:
                # Finish cancellations persisted before this never-submitted
                # case was distinguished from uncertain remote termination.
                attempt = self.store.cancel(attempt_id)
                if attempt["cleanup_complete"]:
                    return attempt
            job = self.client.get_job(attempt["job_name"])
            if job is None:
                if attempt["cleanup_complete"]:
                    if not attempt["objects_cleaned"]:
                        self._cleanup_objects(attempt, None, defer_gc_transport_errors=defer_gc_transport_errors)
                    return self.store.get(attempt_id)
                if (attempt["state"] in {"prepared", "submitting"}
                        and attempt["job_uid"] is None and attempt["pod_uid"] is None):
                    # No worker can start before binding its observed Job UID
                    # in this ledger. Resubmission of a never-bound attempt is
                    # safe even after an uncertain CREATE response; the name is
                    # deterministic, and a stale Pod cannot acquire a new owner.
                    envelope = attempt["envelope"]
                    return self.submit(envelope["scope"], envelope["run_id"], handler=envelope["handler"],
                                       payload=envelope["payload"], profile_id=envelope["profile_id"])
                self.store.note(attempt_id, pending_reason="Job missing; remote termination is unproven")
                return self.store.get(attempt_id)
            self._verify_object(attempt, job, attempt["job_name"])
            if attempt["cleanup_complete"]:
                if job["metadata"]["uid"] != attempt["job_uid"]:
                    raise AttemptFenced("Reclaimed Job name now refers to a different UID")
                self._cleanup_objects(attempt, job, defer_gc_transport_errors=defer_gc_transport_errors)
                return self.store.get(attempt_id)
            attempt = self.store.bind_job(attempt_id, job["metadata"]["uid"])
            pods = self._owned_pods(attempt)
            pending, termination_errors = [], []
            for pod in pods:
                for item in (*pod.get("status", {}).get("initContainerStatuses", []),
                             *pod.get("status", {}).get("containerStatuses", [])):
                    exited = item.get("state", {}).get("terminated", {})
                    if exited.get("exitCode") not in {None, 0}:
                        message = str(exited.get("message", ""))[:4096]
                        token = self.store.worker_token(attempt_id)
                        message = message.replace(token, "[redacted]").replace(
                            base64.b64encode(token.encode()).decode(), "[redacted]")
                        termination_errors.append(f"{item.get('name', 'container')}: exit {exited.get('exitCode')} "
                                                  f"{exited.get('reason', '')}: {message}")
                terminal = self.store.observe_pod(attempt_id, pod)
                if terminal:
                    self._remove_finalizer("pod", pod, POD_FINALIZER)
                else:
                    pending.append(self._pending_reason(pod))
                    # A replacement or duplicate Pod may reserve Kubernetes
                    # resources, but the start CAS can never let it execute.
                    if attempt["pod_uid"] and attempt["pod_uid"] != pod["metadata"]["uid"]:
                        self.client.delete_pod(pod["metadata"]["name"], uid=pod["metadata"]["uid"],
                                               grace_seconds=self.configuration.termination_seconds)
            recorded = self.store.pods(attempt_id)
            missing_live = {row["uid"] for row in recorded if not row["terminal"]} - {pod["metadata"]["uid"] for pod in pods}
            if missing_live:
                pending.append("Previously live Pod disappeared; termination remains unproven")
            if attempt["state"] == "cancelling" and not job["metadata"].get("deletionTimestamp"):
                self.client.delete_job(attempt["job_name"], uid=attempt["job_uid"],
                                       grace_seconds=self.configuration.termination_seconds)
            terminal_conditions = any(condition.get("status") == "True" and condition.get("type") in {"Complete", "Failed"}
                                      for condition in job.get("status", {}).get("conditions", []))
            # The foreground-deletion finalizer is removed by the Kubernetes
            # GC only after blocking dependents have been removed. Our finalizer
            # retains the Job itself until that evidence has been persisted.
            deleted_dependents = (bool(job["metadata"].get("deletionTimestamp"))
                                  and "foregroundDeletion" not in job["metadata"].get("finalizers", []))
            no_live = not pending and all(row["terminal"] for row in recorded)
            if no_live and (terminal_conditions or deleted_dependents):
                attempt = self.store.mark_reclaimed(attempt_id, failed_reason="; ".join(termination_errors)[:4096] or None)
                self._cleanup_objects(attempt, job, defer_gc_transport_errors=defer_gc_transport_errors)
                return self.store.get(attempt_id)
            self.store.note(attempt_id, pending_reason="; ".join(pending) or "Waiting for Kubernetes terminal evidence",
                            error="; ".join(termination_errors)[:4096] or None)
            return self.store.get(attempt_id)

    def reconcile_all(self):
        results = []
        for attempt in self.store.list(unreclaimed_only=True):
            try:
                results.append(self.reconcile(attempt["attempt_id"]))
            except Exception as exc:
                self.store.note(attempt["attempt_id"], error=str(exc))
                results.append(self.store.get(attempt["attempt_id"]))
        return results

    def wait(self, attempt_id, *, timeout=None, cancelled=None, poll_seconds=.25):
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if cancelled is not None and cancelled():
                self.cancel(attempt_id)
            attempt = self.reconcile(attempt_id, defer_gc_transport_errors=True)
            if attempt["cleanup_complete"]:
                return attempt
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Remote attempt is still active or awaiting verified reclamation")
            time.sleep(poll_seconds)

    def snapshot(self):
        snapshot = {"backend": "kubernetes", "namespace": self.configuration.namespace,
                "control_plane_replicas": 1, "attempts": self.store.list(),
                "profiles": [{"id": profile.id, "profile_sha256": profile.sha256,
                              "image": profile.image, "handlers": list(profile.handlers),
                              "resources": profile.resources.to_dict()}
                             for profile in self.configuration.profiles.values()]}
        try:
            snapshot["nodes"] = [{"name": node.get("metadata", {}).get("name"),
                "ready": any(condition.get("type") == "Ready" and condition.get("status") == "True"
                             for condition in node.get("status", {}).get("conditions", [])),
                "unschedulable": bool(node.get("spec", {}).get("unschedulable")),
                "capacity": node.get("status", {}).get("capacity", {}),
                "allocatable": node.get("status", {}).get("allocatable", {})}
                for node in self.client.list_nodes()]
        except ClusterUnavailable as exc:
            snapshot["nodes"] = []
            snapshot["node_inventory_error"] = str(exc)
        return snapshot
