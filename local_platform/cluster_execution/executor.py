"""Real Kubernetes Job lifecycle, authenticated worker fencing and reclamation."""
from __future__ import annotations

import base64
import json
import os
from pathlib import PurePosixPath
import threading
import time
from typing import TYPE_CHECKING

from local_platform.execution_capacity.resources import Resources
from .gpu_placement import allocatable_gpus, apply_gpu_node_binding, gpu_node_digest, node_ready, physical_gpu_slots
from .models import (JOB_FINALIZER, POD_FINALIZER, AttemptConflict, AttemptFenced,
                     ClusterUnavailable, canonical_json, dns_label, internal_callbacks, resource_quantity)
from .store import AttemptStore
from .protocol import AttemptProtocol
from .profile_v2 import container_resources, paired_topology, peer_role

if TYPE_CHECKING:
    # Offline Job readers use the same renderer and resource checks without a transport.
    from .kubernetes import KubernetesClient


def _contains(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and _contains(actual[key], value)
                                                for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _contains(left, right) for left, right in zip(actual, expected))
    return actual == expected


def input_claim_mib(size):
    """Request headroom for a worker's generic ephemeral input volume."""
    return size + max(16, (size + 9) // 10)


def _resources(requirements, *, gpu_resource="nvidia.com/gpu"):
    request = Resources.from_dict(requirements)
    value = {"cpu": str(request.cpu_slots), "memory": f"{request.memory_mib}Mi",
             "ephemeral-storage": f"{request.ephemeral_storage_mib}Mi"}
    if request.gpu_count and gpu_resource is not None:
        value[gpu_resource] = str(request.gpu_count)
    return {"requests": dict(value), "limits": dict(value)}


def _mount_published_input(pod, claim, area, subpath, input_root):
    volume = "published-" + area
    pod["volumes"].append({"name": volume, "persistentVolumeClaim": {"claimName": claim, "readOnly": True}})
    initializer, = pod["initContainers"]
    if area == "model":
        initializer["env"].append({"name": "SIM_PLATFORM_VERIFY_MOUNTED_MODEL", "value": "1"})
    for container in (initializer, *pod["containers"]):
        mounts = container["volumeMounts"]
        if any(m["name"] == "execution-inputs" and m["mountPath"] == input_root for m in mounts):
            mounts.append({"name": volume, "mountPath": input_root + "/" + area, "subPath": subpath, "readOnly": True})
        for mount in mounts:
            path = PurePosixPath(mount.get("subPath", "."))
            if mount["name"] == "execution-inputs" and path.is_relative_to(area):
                mount.update(name=volume, subPath=str(PurePosixPath(subpath) / path.relative_to(area)), readOnly=True)


def _input_not_accepted(error):
    from .kubernetes import KubernetesError, KubernetesTransportUnavailable

    if isinstance(error, KubernetesError):
        return 400 <= error.status_code < 500 and error.status_code not in (408, 409)
    if isinstance(error, KubernetesTransportUnavailable):
        import httpx
        return isinstance(error.__cause__, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
    return False


class ClusterExecutor(AttemptProtocol):
    def __init__(self, store: AttemptStore, client: KubernetesClient, configuration, *, lookup_recipe=None,
                 object_ca_config_map=None):
        if client.namespace != configuration.namespace:
            raise ValueError("Kubernetes client and execution configuration namespaces differ")
        if internal_callbacks(configuration.callback_url) and not hasattr(store, "invalidate_absent_pods"):
            raise ValueError("The internal worker protocol requires the PostgreSQL authority")
        super().__init__(store, configuration, lookup_recipe=lookup_recipe)
        self.object_ca_config_map = (dns_label(object_ca_config_map, "object CA ConfigMap")
                                     if object_ca_config_map is not None else None)
        if configuration.artifact_backend == "s3":
            from .artifact_store.api import configured_artifacts
            self.artifacts = configured_artifacts(store)
            if self.artifacts is None:
                raise ValueError("Object-backed execution requires a configured versioned bucket")
        self.client = client
        self.lock = threading.RLock()

    @classmethod
    def from_configuration(cls, directory, configuration, *, lookup_recipe=None):
        from .kubernetes import KubernetesClient

        store = AttemptStore.from_environment(directory, startup_seconds=configuration.startup_seconds,
            lease_seconds=configuration.lease_seconds,exit_seconds=configuration.exit_seconds,finalize_seconds=configuration.finalize_seconds)
        client = None
        try:
            client = KubernetesClient.from_configuration(configuration)
            return cls(store, client, configuration, lookup_recipe=lookup_recipe,
                       object_ca_config_map=os.environ.get("SIM_PLATFORM_WORKER_OBJECT_CA_CONFIG_MAP"))
        except BaseException:
            try:
                if client is not None:
                    client.close()
            finally:
                store.close()
            raise

    def close(self):
        """Stop observing; durable remote attempts are preserved across restarts."""
        if self.artifacts is not None:
            self.artifacts.objects.close()
        self.client.close()
        self.store.close()

    def _attempt_profile(self, attempt):
        snapshot = attempt["envelope"].get("profile_snapshot")
        if snapshot:
            from .configuration import ClusterProfile
            profile = ClusterProfile.from_dict(snapshot, frozen_snapshot=True)
        else:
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
        startup = profile.budget("startup_seconds", config.startup_seconds)
        termination = profile.budget("termination_seconds", config.termination_seconds)
        requirements = Resources.from_dict(envelope["requirements"])
        mounts, volume_specs = [], []
        from .artifacts import OBJECT_SCHEMA
        objects = envelope["payload"].get("schema") == OBJECT_SCHEMA
        prepared = envelope["payload"].get("prepared_generation")
        replica = config.evaluation_input_replicas.get(profile.id) if objects and not prepared else None
        if replica and not any(envelope["payload"].get(area + "_inputs") for area in ("source", "model")):
            replica = None
        # A queued snapshot can outlive the site's replica. Recheck before creating a new Job.
        if not prepared and not replica:
            profile.check_source_scratch()
        if objects:
            bound = {"sizeLimit":f"{requirements.ephemeral_storage_mib}Mi"}
            if prepared:
                # Mount siblings on the image. runc cannot create a nested target on a
                # previously mounted read-only /inputs containing only the plan bundle.
                for name in ("bundle", "generation-input-stage.json"):
                    mounts.append({"name": "execution-inputs", "mountPath": config.input_root + "/" + name,
                                   "subPath": name, "readOnly": True})
            else:
                mounts.append({"name":"execution-inputs","mountPath":config.input_root,"readOnly":True})
            mounts.append({"name":"execution-outputs","mountPath":config.output_root})
            storage_class = None if prepared or replica else config.input_storage_classes.get(profile.id)
            if storage_class:
                size = requirements.ephemeral_storage_mib
                input_volume = {"ephemeral": {"volumeClaimTemplate": {"metadata": {"labels": self._labels(attempt)}, "spec": {
                    "accessModes": ["ReadWriteOnce"], "storageClassName": storage_class,
                    "resources": {"requests": {"storage": f"{input_claim_mib(size)}Mi"}},
                }}}}
            else:
                input_volume = {"emptyDir": dict(bound)}
            volume_specs.extend([{"name":"execution-inputs", **input_volume},
                                 {"name":"execution-outputs","emptyDir":dict(bound)}])
            if prepared:
                from .generation_release import CACHE_MOUNT
                publisher = envelope["handler"] == "generation.freeze"
                volume_specs.append({"name": "generation-cache", "persistentVolumeClaim": {
                    "claimName": prepared["claim"], "readOnly": not publisher}})
                mounts.append({"name": "generation-cache", "mountPath": CACHE_MOUNT,
                               "subPath": prepared["key"], "readOnly": True})
                for area in ("model", "source"):
                    if envelope["payload"].get(area + "_inputs"):
                        mounts.append({"name": "generation-cache", "mountPath": config.input_root + "/" + area,
                                       "subPath": prepared["key"] + "/" + area, "readOnly": True})
            if envelope["payload"].get("source_inputs"):
                from .artifact_store.source_layout import layout
                for area, path in layout(envelope["payload"]["source_inputs"]["layout"]).items():
                    mounts.append({"name":"generation-cache" if prepared else "execution-inputs",
                                   "mountPath":str(PurePosixPath(config.runtime_root) / path),
                                   "subPath":(prepared["key"] + "/" if prepared else "") + "source/" + area,
                                   "readOnly":True})
            for volume in config.volumes:
                if not volume.read_only:
                    raise ValueError("Only read-only runtime volumes may accompany object-backed workers")
                mount = {"name":volume.name,"mountPath":volume.mount_path,"readOnly":True}
                if volume.sub_path:
                    mount["subPath"] = volume.sub_path
                mounts.append(mount)
                volume_specs.append({"name":volume.name,"persistentVolumeClaim":{"claimName":volume.claim_name,"readOnly":True}})
        else:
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
        if prepared:
            environment.extend({"name": name, "value": "/tmp/" + folder} for name, folder in (
                ("SIM_PLATFORM_GENERATION_CACHE", "generation-cache"), ("NUMBA_CACHE_DIR", "numba"),
                ("TORCH_EXTENSIONS_DIR", "torch-extensions"), ("TORCHINDUCTOR_CACHE_DIR", "torch-inductor"),
                ("MPLCONFIGDIR", "matplotlib"), ("XDG_CACHE_HOME", "cache")))
        if internal_callbacks(envelope["callback_url"]):
            environment.append({"name": "SIM_PLATFORM_BOOTSTRAP_WAIT_SECONDS", "value": str(startup)})
        if config.callback_ca_config_map:
            volume_specs.append({"name": "callback-ca", "configMap": {"name": config.callback_ca_config_map,
                                 "items": [{"key": "ca.crt", "path": "ca.crt"}]}})
            mounts.append({"name": "callback-ca", "mountPath": "/var/run/sim-platform-trust", "readOnly": True})
            environment.append({"name": "SIM_PLATFORM_CONTROLLER_CA", "value": "/var/run/sim-platform-trust/ca.crt"})
        if objects and self.object_ca_config_map:
            # Staging and the fenced worker use urllib for signed object transfers.
            # Neither the peer nor the Job needs an S3 access key.
            volume_specs.append({"name": "object-ca", "configMap": {"name": self.object_ca_config_map,
                                 "items": [{"key": "ca.crt", "path": "ca.crt"}]}})
            mounts.append({"name": "object-ca", "mountPath": "/run/sim-object-ca", "readOnly": True})
            environment.append({"name": "SSL_CERT_FILE", "value": "/run/sim-object-ca/ca.crt"})
        if requirements.gpu_count:
            environment.append({"name": "SIM_PLATFORM_CONTAINER_GPU_COUNT", "value": str(requirements.gpu_count)})
            environment.append({"name": "NVIDIA_DRIVER_CAPABILITIES", "value": "compute,utility,graphics,display"})
        else:
            environment.extend(({"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"},
                                {"name": "CUDA_VISIBLE_DEVICES", "value": ""}))
        topology = paired_topology(envelope)
        worker_requirements = container_resources(envelope["requirements"], topology)
        gpu_resource = profile.gpu_class.resource_name if profile.gpu_class else None
        pod_spec = {"restartPolicy": "Never", "automountServiceAccountToken": False,
            "serviceAccountName": profile.service_account, "terminationGracePeriodSeconds": termination,
            "containers": [{"name": "worker", "image": profile.image, "imagePullPolicy": "IfNotPresent",
                "terminationMessagePolicy": "FallbackToLogsOnError",
                "command": list(profile.command), "env": environment, "resources": _resources(worker_requirements, gpu_resource=gpu_resource),
                "volumeMounts": mounts, "securityContext": {"allowPrivilegeEscalation": False,
                    "capabilities": {"drop": ["ALL"]}}}],
            "volumes": volume_specs
                + [{"name": "execution-request", "configMap": {"name": config_name}},
                   {"name": "execution-scratch", "emptyDir": {"sizeLimit": f"{requirements.ephemeral_storage_mib}Mi"}}]}
        # The fixed initializer alone sees the PVC base. The task worker only
        # receives its own attempt directory, including during network failure.
        # The initializer needs aggregate CPU, memory and storage but no device.
        init_resources = _resources(envelope["requirements"], gpu_resource=None)
        if objects:
            init_env = [v for v in environment if v["name"] not in {"NVIDIA_DRIVER_CAPABILITIES","NVIDIA_VISIBLE_DEVICES","CUDA_VISIBLE_DEVICES","SIM_PLATFORM_CONTAINER_GPU_COUNT"}]
            init_env.extend([{"name":"NVIDIA_VISIBLE_DEVICES","value":"void"},{"name":"CUDA_VISIBLE_DEVICES","value":""}])
            staging_rate = config.input_staging_mib_per_second.get(profile.id)
            if staging_rate is not None:
                init_env.append({"name": "SIM_PLATFORM_STAGE_MIB_PER_SECOND", "value": str(staging_rate)})
            init_mounts = [dict(v) for v in mounts if v["name"] in {
                "execution-request", "execution-scratch", "callback-ca", "object-ca"}]
            init_mounts.append({"name": "execution-inputs", "mountPath": config.input_root, "readOnly": False})
            if prepared:
                cache_mount = {"name": "generation-cache", "mountPath": CACHE_MOUNT, "readOnly": not publisher}
                if not publisher:
                    cache_mount["subPath"] = prepared["key"]
                init_mounts.append(cache_mount)
            staging_image = config.input_staging_images.get(profile.id)
            # A dedicated transfer image provides its own Python on PATH.
            staging_python = "python" if staging_image else profile.command[0]
            pod_spec["initContainers"] = [{"name":"stage-inputs","image":staging_image or profile.image,"imagePullPolicy":"IfNotPresent",
                "terminationMessagePolicy":"FallbackToLogsOnError",
                "command":[staging_python,"-m","local_platform.cluster_execution.artifact_store.worker_io"],
                "resources":init_resources,"env":init_env,"volumeMounts":init_mounts,
                "securityContext":{"allowPrivilegeEscalation":False,"capabilities":{"drop":["ALL"]}}}]
            if prepared:
                for container in (pod_spec["containers"][0], pod_spec["initContainers"][0]):
                    container["securityContext"]["readOnlyRootFilesystem"] = True
        else:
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
        if topology:
            if not objects:
                raise ValueError("Paired execution requires immutable object-backed inputs")
            peer_mount = {"name": "execution-ipc", "mountPath": "/run/sim-pair"}
            mounts.append(peer_mount)
            role = peer_role(topology)
            companion = topology[role + "_resources"]
            scratch = role + "-scratch"
            pod_spec["volumes"].extend([
                {"name": "execution-ipc", "emptyDir": {"sizeLimit": "1Mi"}},
                {"name": scratch, "emptyDir": {"sizeLimit": f"{companion['ephemeral_storage_mib']}Mi"}},
            ])
            peer_env = [item for item in environment if item["name"] in {
                "SIM_PLATFORM_JOB_ENVELOPE_PATH", "SIM_PLATFORM_POD_UID", "SIM_PLATFORM_OUTPUT_ROOT",
                "SIM_PLATFORM_RUNTIME_ROOT", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED"}]
            peer_mounts = [item for item in mounts if item["name"] in {"execution-ipc", "execution-request"}]
            if role == "policy":
                if topology["adapter"] == "pi05-robotwin":
                    environment.append({"name": "SIM_PLATFORM_ROBOTWIN_CACHE", "value": "/tmp/robotwin-cache"})
                    command = ["python", "/var/run/sim-platform/robotwin_peer.py"]
                elif topology["adapter"] in {"maniskill-ppo", "maniskill-rgb-sac"}:
                    command = ["python", "-m", "local_platform.maniskill_execution.paired"]
                elif topology["adapter"] == "pi05-robodojo":
                    peer_mounts.extend(item for item in mounts if item["name"] == "execution-outputs")
                    from local_platform.robodojo.contracts import ASSET_REVISION
                    command = ["python", "-m", "local_platform.cluster_execution.robodojo_peer"]
                    for subpath, destination in (("model", topology["checkpoint_id"] + "/" + ASSET_REVISION),
                                                 ("model/tokenizer", "robodojo-pi05-tokenizer")):
                        peer_mounts.append({"name": "execution-inputs", "subPath": subpath, "readOnly": True,
                                            "mountPath": config.runtime_root + "/.models/" + destination})
                else:
                    command = ["python", "-m", "local_platform.robocasa_execution.paired"]
                area = ("model/checkpoints" if topology["adapter"] in {"maniskill-ppo", "maniskill-rgb-sac"}
                        else "model")
                peer_mounts.append({"name": "execution-inputs", "mountPath": config.input_root + "/" + area,
                                    "subPath": area, "readOnly": True})
                peer_env.append({"name": "SIM_PLATFORM_INPUT_ROOT", "value": config.input_root})
                if Resources.from_dict(companion).gpu_count:
                    peer_env.extend([{"name": "SIM_PLATFORM_CONTAINER_GPU_COUNT", "value": "1"},
                                     {"name": "NVIDIA_DRIVER_CAPABILITIES", "value": "compute,utility"}])
                else:
                    peer_env.extend([{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"},
                                     {"name": "CUDA_VISIBLE_DEVICES", "value": ""}])
            elif topology["adapter"] == "octo-simpler":
                mounts.append({"name": "execution-inputs", "mountPath": config.runtime_root + "/.models/octo",
                               "subPath": "model", "readOnly": True})
                command = ["python", "-m", "local_platform.simpler_execution.paired"]
                peer_env.extend([{"name": "SIM_PLATFORM_CONTAINER_GPU_COUNT",
                                  "value": str(Resources.from_dict(companion).gpu_count)},
                                 {"name": "NVIDIA_DRIVER_CAPABILITIES", "value": "compute,utility,graphics,display"}])
                peer_mounts.extend(item for item in mounts if item["name"] == "execution-outputs"
                                   or item.get("subPath", "").startswith("source/"))
            else:
                command = ["python", "-m", "local_platform.libero_execution.paired"]
                peer_env.extend([{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"},
                                 {"name": "CUDA_VISIBLE_DEVICES", "value": ""}])
                peer_mounts.extend(item for item in mounts if item["name"] == "execution-outputs"
                                   or item["name"] == "execution-inputs" and "subPath" in item)
            pod_spec["containers"].append({
                "name": role, "image": topology[role + "_image"], "imagePullPolicy": "IfNotPresent",
                "command": command, "env": peer_env, "terminationMessagePolicy": "FallbackToLogsOnError",
                "volumeMounts": [*peer_mounts, {"name": scratch, "mountPath": "/tmp"}],
                "resources": _resources(companion, gpu_resource=gpu_resource), "securityContext": pod_spec["containers"][0]["securityContext"],
            })
        if "warmup" in envelope["payload"].get("invocation", {}):
            for container in pod_spec["containers"]:
                container["env"].append({"name": "SIM_PLATFORM_EVALUATION_WARMUP", "value": "1"})
            if topology["adapter"] == "pi05-robocasa":
                pod_spec["containers"][-1]["command"] = [
                    "python", "-m", "local_platform.cluster_pod.prewarm_policy", "peer", topology["adapter"]]
        model_claim = config.model_input_claims.get(profile.id)
        model = envelope["payload"].get("model_inputs")
        if objects and model_claim and model and not prepared:
            if any(model.get(k) != v for k, v in profile.model_artifact.items()):
                raise ValueError("Model claim differs from the frozen profile binding")
            _mount_published_input(pod_spec, model_claim, "model", model["sha256"], config.input_root)
        if replica:
            seals = {}
            for area in ("source", "model"):
                binding = envelope["payload"].get(area + "_inputs")
                if binding:
                    if any(binding.get(k) != v for k, v in getattr(profile, area + "_artifact").items()):
                        raise ValueError("Published evaluation input differs from the frozen profile binding")
                    seals[area] = replica[area]
            if "source" in seals:
                source = envelope["payload"]["source_inputs"]
                _mount_published_input(pod_spec, replica["claim"], "source", source["sha256"] + "/source", config.input_root)
                if topology and topology["adapter"] == "pi05-robodojo":
                    from local_platform.robodojo import camera_materials, kit
                    from local_platform.robodojo.contracts import ROOT
                    mounts.append({"name": "published-source", "subPath": kit.subpath(ROOT), "readOnly": True,
                                   "mountPath": str(kit.extension_directory(config.runtime_root))})
                    mounts.append({"name": "published-source", "subPath": camera_materials.subpath(ROOT), "readOnly": True,
                                   "mountPath": str(camera_materials.directory(config.runtime_root))})
            checked = {"name": "SIM_PLATFORM_EVALUATION_INPUT_SEALS", "value": json.dumps(seals, sort_keys=True)}
            pod_spec["initContainers"][0]["env"].append(checked)
            environment.append(checked)
        if profile.policy:
            from .profile_v2 import effective_placement
            pod_spec.update(effective_placement(profile))
        elif profile.gpu_class:
            pod_spec["nodeSelector"] = dict(profile.gpu_class.node_selector)
        if profile.gpu_class:
            bindings = self.store.gpu_node_bindings(attempt["attempt_id"])
            if bindings is not None:
                try:
                    apply_gpu_node_binding(pod_spec, bindings)
                except ValueError as exc:
                    raise AttemptFenced(f"Invalid GPU placement binding: {exc}") from exc
        security = {key: value for key, value in (("runAsUser", profile.run_as_user),
                    ("runAsGroup", profile.run_as_group), ("fsGroup", profile.fs_group)) if value is not None}
        if security:
            if (prepared or replica) and "fsGroup" in security:
                security["fsGroupChangePolicy"] = "OnRootMismatch"
            pod_spec["securityContext"] = security
        metadata = self._metadata(attempt, attempt["job_name"])
        if objects and (prepared or replica) and (model or envelope["payload"].get("source_inputs")):
            # Only these two staging paths keep every fixed input on a separate volume.
            metadata["annotations"]["execution.sim-platform.io/volume-inputs"] = attempt["request_sha256"]
        metadata["finalizers"] = [JOB_FINALIZER]
        return {"apiVersion": "batch/v1", "kind": "Job", "metadata": metadata,
            "spec": {"parallelism": 1, "completions": 1, "backoffLimit": 0,
                     "activeDeadlineSeconds": profile.wall_seconds + startup + (termination if profile.policy else 0),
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
        topology = paired_topology(attempt["envelope"])
        for manifest, create, get in ((secret, self.client.create_secret, self.client.get_secret),
                                      (request, self.client.create_config_map, self.client.get_config_map)):
            existing = get(manifest["metadata"]["name"])
            if manifest is request and topology and topology["adapter"] == "pi05-robotwin":
                from .paired_peer_source import peer_sources
                stored = None if existing is None else {k: v for k, v in existing.get("data", {}).items()
                                                         if k != "envelope.json"}
                request["data"].update(peer_sources(topology["transport_sha256"], stored))
            kind = manifest["kind"]
            if existing is None:
                self.store.begin_input_write(attempt["attempt_id"], kind)
                try:
                    existing = create(manifest)
                except AttemptConflict:
                    existing = get(manifest["metadata"]["name"])
                except ClusterUnavailable as exc:
                    # Rejection or failure to connect proves that no late object can
                    # arrive from this request. An ambiguous POST must survive restart.
                    if _input_not_accepted(exc):
                        self.store.resolve_input_write(attempt["attempt_id"], kind)
                    raise
            if existing is None:
                raise ClusterUnavailable("Kubernetes execution input creation could not be confirmed")
            self._verify_object(attempt, existing, manifest["metadata"]["name"])
            if existing.get("immutable") is not True or existing.get("data") != manifest["data"]:
                raise AttemptFenced("Kubernetes immutable request or worker credential changed")
            self.store.resolve_input_write(attempt["attempt_id"], kind)

    def _validate_placement(self, profile, *, attempt_id, assigned_node=None):
        bindings = self.store.gpu_node_bindings(attempt_id) if profile.gpu_class else None
        self._validate_gpu_nodes(profile, assigned_node=assigned_node, bindings=bindings)
        if profile.policy:
            placement = profile.policy["placement"]
            priority = placement.get("priorityClassName")
            runtime = placement.get("runtimeClassName")
            if priority and (self.client.get_priority_class(priority) or {}).get("preemptionPolicy") != "Never":
                raise ClusterUnavailable("Batch PriorityClass must exist with preemptionPolicy Never")
            if runtime and self.client.get_runtime_class(runtime) is None:
                raise ClusterUnavailable("Trusted RuntimeClass is absent")

    def _validate_gpu_nodes(self, profile, *, assigned_node=None, bindings=None):
        gpu = profile.gpu_class
        if gpu is None:
            return
        selector = ",".join(f"{key}={value}" for key, value in sorted(gpu.node_selector.items()))
        nodes = self.client.list_nodes(label_selector=selector)
        if not nodes:
            raise ClusterUnavailable("No nodes advertise the trusted GPU allocation class")
        required = physical_gpu_slots(profile)
        maximum, matched = 0, False
        for node in nodes:
            # Affinity excludes unsized nodes, including new nodes sharing the same device labels.
            name = node.get("metadata", {}).get("name")
            if assigned_node is not None and name != assigned_node:
                continue
            if bindings is not None and name not in bindings:
                continue
            # Match calibration while a node drains or its plugin restarts. A
            # cordon does not evict an assigned Pod or waive its device checks.
            if assigned_node is None and (node.get("spec", {}).get("unschedulable") or not node_ready(node)):
                continue
            try:
                if bindings is not None and gpu_node_digest(node) != bindings[name]:
                    raise ClusterUnavailable("GPU node identity or resources changed since calibration")
                matched = True
                devices = allocatable_gpus(node, gpu)
            except ValueError as exc:
                raise ClusterUnavailable(str(exc)) from exc
            if assigned_node is None or node_ready(node):
                maximum = max(maximum, devices)
        if bindings is not None and not matched:
            raise ClusterUnavailable("No matching node in this attempt's GPU calibration")
        if maximum < required:
            if gpu.paired_time_slicing:
                raise ClusterUnavailable("Paired time-slicing requires one Ready GPU with both replicas allocatable")
            if assigned_node is not None:
                raise ClusterUnavailable("Assigned node does not meet the verified exclusive GPU reservation")
            if required > 1:
                raise ClusterUnavailable("Paired execution needs two exclusive GPUs on the same node")
            raise ClusterUnavailable("No schedulable node has an allocatable exclusive GPU")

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
                manifest = self._manifest(attempt)
                for volume in manifest["spec"]["template"]["spec"].get("volumes", []):
                    if "ephemeral" in volume:
                        name = volume["ephemeral"]["volumeClaimTemplate"]["spec"]["storageClassName"]
                        if (self.client.storage_class(name) or {}).get("reclaimPolicy") != "Delete":
                            raise ClusterUnavailable("Ephemeral execution inputs require a Delete storage class")
                self._validate_placement(self._attempt_profile(attempt), attempt_id=attempt_id)
                with self.store.input_guard(attempt_id) as acquired:
                    if not acquired:
                        return self.store.get(attempt_id)
                    # Do not provision a credential for an unexpected pre-existing Job.
                    job = self.client.get_job(attempt["job_name"])
                    if job is not None:
                        self.store.require_job_submission(attempt)
                        self._verify_object(attempt, job, attempt["job_name"])
                    elif attempt["job_uid"] is not None:
                        raise AttemptFenced("Existing Job disappeared; never recreate an accepted attempt")
                    self.store.freeze_manifest(attempt_id, manifest)
                    self._ensure_inputs(attempt)
                if job is None:
                    # Commit the final authorization after all input writes.
                    attempt = self.store.submission_started(attempt_id)
                    if attempt["job_uid"] is not None:
                        raise AttemptFenced("Another controller already bound this Job")
                    try:
                        job = self.client.create_job(manifest)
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
                from .kubernetes import KubernetesTransportUnavailable
                if isinstance(exc, KubernetesTransportUnavailable) and hasattr(self.store,'uncertain_create'):
                    self.store.uncertain_create(attempt_id,exc)
                self.store.note(attempt['attempt_id'], error=str(exc))
                raise

    def _delete_object(self, attempt, kind, name, uid, delete, **options):
        authorize = getattr(self.store, 'authorize_delete', None)
        intent = authorize(attempt['attempt_id'],kind,name,uid) if authorize else None
        try:
            delete(name,uid=uid,**options)
        except ClusterUnavailable as exc:
            from .kubernetes import temporary_api_failure
            if intent is not None and temporary_api_failure(exc):
                self.store.acknowledge_delete(attempt['attempt_id'],intent,error=str(exc))
            raise
        if intent is not None:
            self.store.acknowledge_delete(attempt['attempt_id'],intent)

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
            for variable in container.get("env", []):
                if "valueFrom" not in variable:
                    variable.setdefault("value", "")
        if actual.get("resourceClaims"):
            raise AttemptFenced("Worker Pod requested unbudgeted device claims")
        if actual.get("resources"):
            raise AttemptFenced("Pod-level resources are outside the frozen per-container budget")
        containers = actual.get("containers", [])
        if len(containers) != len(desired["containers"]):
            raise AttemptFenced("Execution Pod must contain exactly its budgeted containers")
        initializers = actual.get("initContainers", [])
        if len(initializers) != 1:
            raise AttemptFenced("Worker Pod changed its fixed output-directory initializer")
        # The general comparison accepts API defaults. It cannot detect extra startup fields
        # omitted from the submitted Job, including an init container changed into a sidecar.
        for container, plan in zip((*containers, *initializers), (*desired["containers"], *desired["initContainers"]),
                                   strict=True):
            self._validate_resources(container.pop("resources", {}), plan.pop("resources"))
            self._validate_launch(container, plan, desired.get("securityContext", {}))
            # _contains accepts added fields. A subpath on just one side would split the IPC
            # directory or redirect staged inputs. Compare effective settings even when omitted.
            for part in (container, plan):
                for mount in part.get("volumeMounts", []):
                    mount.setdefault("readOnly", False)
                    mount.setdefault("subPath", "")
                    mount.setdefault("subPathExpr", "")
                    mount.setdefault("mountPropagation", "None")
        # Kubernetes may normalize a requested capacity (for example Mi to Gi).
        for volumes in (actual.get("volumes", []), desired["volumes"]):
            for volume in volumes:
                if "sizeLimit" in volume.get("emptyDir", {}):
                    volume["emptyDir"]["sizeLimit"] = str(resource_quantity(volume["emptyDir"]["sizeLimit"]))
                if "ephemeral" in volume:
                    claim = volume["ephemeral"].get("volumeClaimTemplate", {}).get("spec", {})
                    requests = claim.get("resources", {}).get("requests", {})
                    if "storage" in requests:
                        requests["storage"] = str(resource_quantity(requests["storage"]))
        if attempt["envelope"].get("profile_snapshot"):
            from .profile_v2 import verify_placement
            verify_placement(actual, desired)
            # Kubernetes normally appends two default NoExecute eviction tolerations.
            desired.pop("tolerations", None)
        if not _contains(actual, desired):
            raise AttemptFenced("Worker Pod image, command, storage or device contract changed")
        if (actual.get("hostPID") or actual.get("hostIPC") or actual.get("hostNetwork")
                or actual.get("shareProcessNamespace") or actual.get("ephemeralContainers")):
            raise AttemptFenced("Worker Pod acquired unbudgeted containers or shared namespaces")

    @staticmethod
    def _validate_launch(container, plan, identity):
        # The API may repeat Pod defaults on a container. The effective
        # identity and device access must match those of the frozen worker.
        security = container.get("securityContext", {})
        if (container.get("volumeDevices") or security.get("privileged")
                or security.get("capabilities", {}).get("add")
                or any(k in identity and security.get(k, identity[k]) != identity[k]
                       for k in ("runAsUser", "runAsGroup"))):
            raise AttemptFenced("Worker container identity or device access differs from the frozen Job")
        if (container.get("args", []) != plan.get("args", [])
                or container.get("workingDir", "") != plan.get("workingDir", "")
                or any(container.get(k) for k in ("envFrom", "lifecycle", "restartPolicy", "restartPolicyRules",
                                                  "startupProbe", "livenessProbe", "readinessProbe"))):
            raise AttemptFenced("Worker container launch differs from the frozen Job")

    @staticmethod
    def _validate_resources(actual, expected):
        if actual.get("claims"):
            raise AttemptFenced("Worker container requested unbudgeted device claims")
        for kind in ("requests", "limits"):
            values = actual.get(kind, {})
            if set(values) != set(expected[kind]) or any(
                    resource_quantity(values[key]) != resource_quantity(value) for key, value in expected[kind].items()):
                raise AttemptFenced("Worker Pod resources differ from its complete frozen reservation")

    def _gpu_start_blocker(self, attempt, job, pods):
        """Require one possible claimant before the first GPU grant, even across restarts."""
        if (attempt["pod_uid"] or attempt["state"] != "submitted"
                or not attempt["envelope"]["requirements"]["gpu_memory_mib"]):
            return None
        actual = job.get("spec")
        expected = self._manifest(attempt)["spec"]
        # The attempt annotation identifies the submission. It does not attest to mutable Job settings.
        if (not isinstance(actual, dict) or actual.get("suspend", False) is not False
                or actual.get("completionMode", "NonIndexed") != "NonIndexed"
                or actual.get("podFailurePolicy") is not None
                or any(type(actual.get(field)) is not int or actual[field] != expected[field]
                       for field in ("parallelism", "completions", "backoffLimit", "activeDeadlineSeconds"))):
            return "GPU Job concurrency, retry or deadline differs from its frozen submission"
        if any(c.get("type") in {"FailureTarget", "SuccessCriteriaMet", "Failed", "Complete"}
               and c.get("status") == "True" for c in job.get("status", {}).get("conditions", [])):
            return "GPU Job is already finishing"
        # A terminating or absent sibling can still own devices. Only persisted exit evidence
        # can exclude it. A newly terminal sibling is confirmed by the observation loop first.
        recorded = self.store.pods(attempt["attempt_id"])
        ended = {p["uid"] for p in recorded if p["terminal"]}
        possible = {p["uid"] for p in recorded if not p["terminal"]}
        possible.update(p["metadata"]["uid"] for p in pods
                        if p["metadata"]["uid"] not in ended or p.get("status", {}).get("phase") not in {"Failed", "Succeeded"})
        if len(possible) > 1:
            return "Waiting for exit evidence for multiple GPU Pods of this attempt"
        return None

    def start_worker(self, attempt_id, *, fencing_token, pod_uid, token, evidence):
        with self.lock:
            attempt = self.store.authenticate(attempt_id, fencing_token=fencing_token, token=token)
            job = self.client.get_job(attempt["job_name"])
            if job is None or job.get("metadata", {}).get("deletionTimestamp"):
                raise AttemptFenced("Worker Job is missing or terminating")
            self._verify_object(attempt, job, attempt["job_name"])
            attempt = self.store.bind_job(attempt_id, job["metadata"]["uid"])
            pods = self._owned_pods(attempt)
            matches = [pod for pod in pods if pod["metadata"]["uid"] == pod_uid]
            if len(matches) != 1 or matches[0]["metadata"].get("deletionTimestamp"):
                raise AttemptFenced("Worker Pod UID is not a live child of this attempt")
            if blocker := self._gpu_start_blocker(attempt, job, pods):
                for item in pods:
                    self.store.observe_pod(attempt_id, item)
                raise AttemptFenced(blocker)
            pod = matches[0]
            if not self._assigned(pod):
                raise AttemptFenced("Only an assigned live Kubernetes Pod may start an execution attempt")
            # Container startup can reach this callback before the kubelet's
            # asynchronous Running status update. The assigned Pod UID, immutable
            # spec and measured cgroup bounds establish its startup authority.
            self._validate_pod_spec(attempt, pod)
            self._validate_placement(self._attempt_profile(attempt), attempt_id=attempt_id,
                                     assigned_node=pod["spec"]["nodeName"])
            self.store.observe_pod(attempt_id, pod, eligible=True)
            return super().start_worker(attempt_id, fencing_token=fencing_token, pod_uid=pod_uid,
                                        token=token, evidence=evidence)

    @staticmethod
    def _assigned(pod):
        return (not pod["metadata"].get("deletionTimestamp") and pod.get("spec", {}).get("nodeName")
                and pod.get("status", {}).get("phase") in {"Pending", "Running"})

    def _observe_for_callback(self, attempt, job, pod):
        eligible = (internal_callbacks(attempt["envelope"]["callback_url"])
                    and attempt["state"] in {"submitted", "running"} and not job["metadata"].get("deletionTimestamp")
                    and attempt["pod_uid"] in {None, pod["metadata"]["uid"]} and self._assigned(pod))
        if eligible:
            try:
                self._validate_pod_spec(attempt, pod)
                self._validate_placement(self._attempt_profile(attempt), attempt_id=attempt["attempt_id"],
                                         assigned_node=pod["spec"]["nodeName"])
            except (AttemptFenced, ClusterUnavailable) as exc:
                from .kubernetes import temporary_api_failure
                if temporary_api_failure(exc):
                    self.store.expire_pod_observation(attempt["attempt_id"], pod["metadata"]["uid"])
                else:
                    self.store.observe_pod(attempt["attempt_id"], pod)
                raise
            return self.store.observe_pod(attempt["attempt_id"], pod, eligible=True)
        return self.store.observe_pod(attempt["attempt_id"], pod)

    def cancel(self, attempt_id):
        with self.lock:
            attempt = self.store.cancel(attempt_id)
            if attempt["state"] != "cancelling":
                return attempt
            job = self.client.get_job(attempt["job_name"])
            if job is not None:
                self._verify_object(attempt, job, attempt["job_name"])
                attempt = self.store.bind_job(attempt_id, job["metadata"]["uid"])
                self._delete_object(attempt, "Job", attempt["job_name"], attempt["job_uid"], self.client.delete_job,
                                       grace_seconds=self._manifest(attempt)["spec"]["template"]["spec"]["terminationGracePeriodSeconds"])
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

    def _input_storage_reclaimed(self, attempt, job, pods, recorded):
        spec = job["spec"]["template"]["spec"]
        frozen = self.store.manifest(attempt["attempt_id"])
        if frozen is not None and self.store.uses_input_claim(frozen) != self.store.uses_input_claim(job):
            raise AttemptFenced("Job input volume differs from its frozen submission")
        if not any("ephemeral" in volume for volume in spec.get("volumes", [])):
            return True
        # Delete only already terminated, UID-bound Pods. Keep our Job finalizer and
        # capacity reservation until Kubernetes and its provisioner have collected storage.
        for pod in pods:
            meta = pod["metadata"]
            if not meta.get("deletionTimestamp"):
                self._delete_object(attempt, "Pod", meta["name"], meta["uid"], self.client.delete_pod,
                                    grace_seconds=spec["terminationGracePeriodSeconds"])
        if pods or self.client.input_claims(self._selector(attempt)):
            return False
        names = {row["name"] + "-execution-inputs" for row in recorded}
        for volume in self.client.persistent_volumes():
            ref = volume.get("spec", {}).get("claimRef", {})
            if ref.get("namespace") == self.configuration.namespace and ref.get("name") in names:
                return False
        return True

    def _cleanup_objects(self, attempt, job, *, defer_gc_transport_errors):
        try:
            if job is not None:
                self._remove_finalizer("job", job, JOB_FINALIZER)
                self._delete_object(attempt, "Job", attempt["job_name"], attempt["job_uid"], self.client.delete_job,
                                       grace_seconds=self._manifest(attempt)["spec"]["template"]["spec"]["terminationGracePeriodSeconds"])
            with self.store.input_guard(attempt["attempt_id"]) as acquired:
                if acquired:
                    self._cleanup_inputs(attempt)
        except ClusterUnavailable as exc:
            from .kubernetes import temporary_api_failure
            if not defer_gc_transport_errors or not temporary_api_failure(exc):
                raise
            # Completed GC can still leave a terminating Job visible on a reread.
            # Keep only outstanding collections on the background retry ledger.
            if not attempt["objects_cleaned"]:
                self.store.note(attempt["attempt_id"], pending_reason=f"Object cleanup pending: {exc}")

    def _cleanup_inputs(self, attempt):
        secret_name, config_name = self._names(attempt)
        for kind, name, get, delete in (("Secret", secret_name, self.client.get_secret, self.client.delete_secret),
                                  ("ConfigMap", config_name, self.client.get_config_map, self.client.delete_config_map)):
            document = get(name)
            if document is not None:
                self._verify_object(attempt, document, name)
                # A verified UID settles the POST even if the DELETE reply is lost.
                self.store.resolve_input_write(attempt["attempt_id"], kind)
                self._delete_object(attempt, kind, name, document["metadata"]["uid"], delete)
        self.store.mark_objects_cleaned(attempt["attempt_id"])

    def reconcile(self, attempt_id, *, defer_gc_transport_errors=False):
        with self.lock:
            attempt = self.store.get(attempt_id)
            if attempt["state"] == "cancelling" and attempt["submitted_at"] is None:
                # Finish cancellations persisted before this never-submitted
                # case was distinguished from uncertain remote termination.
                attempt = self.store.cancel(attempt_id)
            if attempt["cleanup_complete"] and attempt["submitted_at"] is None and not attempt["job_uid"]:
                if not attempt["objects_cleaned"]:
                    self._cleanup_objects(attempt, None, defer_gc_transport_errors=defer_gc_transport_errors)
                return self.store.get(attempt_id)
            try:
                job = self.client.get_job(attempt["job_name"])
            except ClusterUnavailable as exc:
                from .kubernetes import temporary_api_failure
                if not defer_gc_transport_errors or not attempt["cleanup_complete"] or not temporary_api_failure(exc):
                    raise
                if not attempt["objects_cleaned"]:
                    self.store.note(attempt_id, pending_reason=f"Object cleanup pending: {exc}")
                return self.store.get(attempt_id)
            if job is None:
                if internal_callbacks(attempt["envelope"]["callback_url"]):
                    self.store.invalidate_absent_pods(attempt_id, [])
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
                    return self.dispatch_attempt(attempt_id)
                self.store.note(attempt_id, pending_reason="Job missing; remote termination is unproven")
                return self.store.get(attempt_id)
            try:
                self._verify_object(attempt, job, attempt["job_name"])
                if attempt["cleanup_complete"]:
                    if job["metadata"]["uid"] != attempt["job_uid"]:
                        raise AttemptFenced("Reclaimed Job name now refers to a different UID")
                    self._cleanup_objects(attempt, job, defer_gc_transport_errors=defer_gc_transport_errors)
                    return self.store.get(attempt_id)
                attempt = self.store.bind_job(attempt_id, job["metadata"]["uid"])
                pods = self._owned_pods(attempt)
            except AttemptFenced:
                if internal_callbacks(attempt["envelope"]["callback_url"]):
                    self.store.invalidate_absent_pods(attempt_id, [])
                raise
            blocker = self._gpu_start_blocker(attempt, job, pods)
            if internal_callbacks(attempt["envelope"]["callback_url"]):
                live = [] if blocker or job["metadata"].get("deletionTimestamp") else [
                    pod["metadata"]["uid"] for pod in pods if self._assigned(pod)]
                self.store.invalidate_absent_pods(attempt_id, live)
            pending, termination_errors = [], []
            for pod in pods:
                # Stray Pods still require reclamation. Their exit codes cannot diagnose the owner.
                current = pod.get("status", {}) if attempt["pod_uid"] in {None, pod["metadata"]["uid"]} else {}
                for item in (*current.get("initContainerStatuses", []), *current.get("containerStatuses", [])):
                    exited = item.get("state", {}).get("terminated", {})
                    if exited.get("exitCode") not in {None, 0}:
                        message = str(exited.get("message", ""))[:4096]
                        token = self.store.worker_token(attempt_id)
                        message = message.replace(token, "[redacted]").replace(
                            base64.b64encode(token.encode()).decode(), "[redacted]")
                        termination_errors.append(f"{item.get('name', 'container')}: exit {exited.get('exitCode')} "
                                                  f"{exited.get('reason', '')}: {message}")
                terminal = (self.store.observe_pod(attempt_id, pod) if blocker
                            else self._observe_for_callback(attempt, job, pod))
                if terminal:
                    self._remove_finalizer("pod", pod, POD_FINALIZER)
                else:
                    pending.append(self._pending_reason(pod))
                    # A replacement or duplicate Pod may reserve Kubernetes
                    # resources, but the start CAS can never let it execute.
                    if attempt["pod_uid"] and attempt["pod_uid"] != pod["metadata"]["uid"]:
                        self._delete_object(attempt, "Pod", pod["metadata"]["name"], pod["metadata"]["uid"], self.client.delete_pod,
                                               grace_seconds=self._manifest(attempt)["spec"]["template"]["spec"]["terminationGracePeriodSeconds"])
            recorded = self.store.pods(attempt_id)
            missing_live = {row["uid"] for row in recorded if not row["terminal"]} - {pod["metadata"]["uid"] for pod in pods}
            if missing_live:
                pending.append("Previously live Pod disappeared; termination remains unproven")
            stop_after_complete = getattr(self.store, 'stop_after_complete', None)
            should_stop = attempt['state'] == 'cancelling' or (stop_after_complete and stop_after_complete(attempt_id))
            if should_stop and not job["metadata"].get("deletionTimestamp"):
                self._delete_object(attempt, "Job", attempt["job_name"], attempt["job_uid"], self.client.delete_job,
                                       grace_seconds=self._manifest(attempt)["spec"]["template"]["spec"]["terminationGracePeriodSeconds"])
            terminal_conditions = any(condition.get("status") == "True" and condition.get("type") in {"Complete", "Failed"}
                                      for condition in job.get("status", {}).get("conditions", []))
            # The foreground-deletion finalizer is removed by the Kubernetes
            # GC only after blocking dependents have been removed. Our finalizer
            # retains the Job itself until that evidence has been persisted.
            deleted_dependents = (bool(job["metadata"].get("deletionTimestamp"))
                                  and "foregroundDeletion" not in job["metadata"].get("finalizers", []))
            no_live = not pending and all(row["terminal"] for row in recorded)
            if no_live and (terminal_conditions or deleted_dependents):
                if not self._input_storage_reclaimed(attempt, job, pods, recorded):
                    self.store.note(attempt_id, pending_reason="Waiting for ephemeral input volume reclamation",
                                    error="; ".join(termination_errors)[:4096] or None)
                    return self.store.get(attempt_id)
                attempt = self.store.mark_reclaimed(attempt_id, failed_reason="; ".join(termination_errors)[:4096] or None)
                self._cleanup_objects(attempt, job, defer_gc_transport_errors=defer_gc_transport_errors)
                return self.store.get(attempt_id)
            self.store.note(attempt_id, pending_reason=blocker or "; ".join(pending) or "Waiting for Kubernetes terminal evidence",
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
        return {**self.configured_snapshot(), **self.node_inventory(),
                "control_plane_replicas": 1, "attempts": self.store.list()}

    def node_inventory(self):
        snapshot = {}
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
