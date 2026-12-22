"""Administrator-owned cluster profiles; requests cannot lower resource budgets."""
from __future__ import annotations

from dataclasses import InitVar, asdict, dataclass, field
import json
from pathlib import Path, PurePosixPath
import re
from urllib.parse import urlsplit

from local_platform.execution_capacity.resources import MAX_QUANTITY, Resources
from .models import dns_label, document_digest, handler_name, identifier


def _url(value, *, allow_http=False):
    parsed = urlsplit(value)
    if (parsed.scheme not in ({"https", "http"} if allow_http else {"https"}) or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("Cluster endpoints require a trusted HTTPS URL without credentials")
    return value.rstrip("/")


def _pinned_image(value):
    return isinstance(value, str) and re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", value) is not None


def _absolute(value):
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts or str(path) != value or value == "/":
        raise ValueError("Volume mount must be a canonical absolute directory")
    return value


@dataclass(frozen=True)
class Volume:
    name: str
    claim_name: str
    mount_path: str
    read_only: bool = True
    sub_path: str | None = None

    def __post_init__(self):
        dns_label(self.name)
        dns_label(self.claim_name, "persistent volume claim")
        _absolute(self.mount_path)
        if type(self.read_only) is not bool:
            raise ValueError("Volume read_only must be explicit")
        if self.sub_path is not None:
            path = PurePosixPath(self.sub_path)
            if not self.sub_path or path.is_absolute() or ".." in path.parts or str(path) != self.sub_path:
                raise ValueError("Volume sub_path must be a canonical relative directory")


@dataclass(frozen=True)
class GPUClass:
    """A homogeneous NVIDIA pool. Only a frozen two-consumer profile may use both replicas."""

    name: str
    product: str
    memory_mib: int
    node_selector: dict[str, str]
    resource_name: str = "nvidia.com/gpu"
    sharing: str = "exclusive"
    homogeneous: bool = True
    reserve_mib: int | None = None

    @property
    def paired_time_slicing(self):
        return self.sharing == "paired-time-slicing"

    @staticmethod
    def selectors(product, sharing):
        labels = {"nvidia.com/gpu.product": product, "execution.sim-platform.io/gpu-sharing": sharing}
        if sharing == "paired-time-slicing":
            # Require these on the Pod too, in case inventory changes before scheduling.
            labels.update({"nvidia.com/gpu.count": "1", "nvidia.com/gpu.replicas": "2",
                           "nvidia.com/gpu.sharing-strategy": "time-slicing"})
        return labels

    def __post_init__(self):
        identifier(self.name, "GPU class")
        if self.paired_time_slicing:
            if (self.resource_name != "nvidia.com/gpu.shared" or type(self.reserve_mib) is not int
                    or self.reserve_mib <= 0 or self.homogeneous is not True):
                raise ValueError("Paired time-slicing requires the shared resource and a positive VRAM reserve")
        elif (self.resource_name != "nvidia.com/gpu" or self.sharing != "exclusive"
              or self.homogeneous is not True or self.reserve_mib is not None):
            raise ValueError("Expected homogeneous exclusive NVIDIA GPUs or a dedicated paired pool")
        if type(self.memory_mib) is not int or self.memory_mib < 1:
            raise ValueError("GPU class memory must be positive MiB")
        if not isinstance(self.product, str) or not self.product or self.product.endswith("-SHARED"):
            raise ValueError("GPU class cannot use shared device-plugin products")
        if (not isinstance(self.node_selector, dict)
                or any(self.node_selector.get(k) != v for k, v in self.selectors(self.product, self.sharing).items())
                or any(not isinstance(k, str) or not isinstance(v, str) or not k or not v
                       for k, v in self.node_selector.items())):
            raise ValueError("GPU class requires matching product and device pool selectors")

    def verified_device_count(self, node):
        """Count physical devices only, regardless of the number of plugin replicas."""
        labels = node.get("metadata", {}).get("labels", {})
        try:
            physical = int(labels["nvidia.com/gpu.count"])
            exposed = int(node["status"]["capacity"][self.resource_name])
            label = labels["nvidia.com/gpu.memory"]
            if not isinstance(label, str) or not label.isascii() or not label.isdecimal():
                raise ValueError("Expected GPU memory in decimal MiB")
            memory = int(label)
            replicas = int(labels.get("nvidia.com/gpu.replicas", "1"))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("GPU node lacks verified physical count and memory metadata") from exc
        if self.paired_time_slicing:
            valid = physical == 1 and replicas == exposed == 2 and node["status"]["capacity"][self.resource_name] == "2"
        else:
            valid = (physical >= 1 and exposed == physical and replicas == 1
                     and labels.get("nvidia.com/gpu.sharing-strategy") in {None, "none", "exclusive"})
        if (not valid or any(labels.get(key) != value for key, value in self.node_selector.items())
                or memory < self.memory_mib or labels.get("nvidia.com/mig.strategy") not in {None, "none"}):
            raise ValueError("GPU class exposes shared, heterogeneous or insufficient devices")
        return physical


@dataclass(frozen=True)
class ClusterProfile:
    id: str
    image: str
    handlers: tuple[str, ...]
    resources: Resources
    wall_seconds: int = 3600
    command: tuple[str, ...] = ("python", "-m", "local_platform.cluster_pod")
    gpu_class: GPUClass | None = None
    service_account: str = "default"
    run_as_user: int | None = None
    run_as_group: int | None = None
    fs_group: int | None = None
    qualification: dict = field(default_factory=dict)
    external_host: dict | None = None
    model_artifact: dict | None = None
    policy: dict | None = None
    source_artifact: dict | None = None
    frozen_snapshot: InitVar[bool] = False

    def __post_init__(self, frozen_snapshot):
        identifier(self.id, "profile")
        if self.policy is not None:
            from . import profile_v2
            profile_v2.fields(self.policy, {"budgets","topology","placement"}, {"budgets","topology","placement"})
            profile_v2.validate(self.policy["topology"], self.policy["budgets"], self.policy["placement"],
                                {"run_as_user":self.run_as_user,"run_as_group":self.run_as_group,"fs_group":self.fs_group},
                                frozen=frozen_snapshot)
            if self.wall_seconds != self.policy["budgets"]["wall_seconds"]:
                raise ValueError("Inconsistent frozen wall budget")
        if not _pinned_image(self.image):
            raise ValueError("Cluster profile image must be pinned by sha256 digest")
        if not self.handlers or len(set(self.handlers)) != len(self.handlers):
            raise ValueError("Cluster profile requires distinct trusted handlers")
        for name in self.handlers:
            handler_name(name)
        if not isinstance(self.resources, Resources):
            raise ValueError("Cluster profile requires validated Resources")
        if type(self.wall_seconds) is not int or not 1 <= self.wall_seconds <= 604800:
            raise ValueError("Cluster profile wall_seconds is outside the execution budget")
        if not self.command or any(not isinstance(v, str) or not v or "\x00" in v for v in self.command):
            raise ValueError("Cluster worker command must be a trusted nonempty argument vector")
        if tuple(self.command[1:]) != ("-m", "local_platform.cluster_pod"):
            raise ValueError("Cluster command must launch the fenced worker with its image-owned Python interpreter")
        dns_label(self.service_account, "worker service account")
        for value in (self.run_as_user, self.run_as_group, self.fs_group):
            if value is not None and (type(value) is not int or not 0 <= value <= 2**31 - 1):
                raise ValueError("Container user/group IDs must be nonnegative integers")
        if not isinstance(self.qualification, dict) or set(self.qualification) - {"vla", "robotwin", "robocasa"}:
            raise ValueError("Unknown trusted model qualification family")
        if self.model_artifact is not None:
            from .artifact_store.repository import parse_ref
            if (not isinstance(self.model_artifact,dict) or set(self.model_artifact)!={"ref","sha256"}
                    or not re.fullmatch(r"[0-9a-f]{64}",str(self.model_artifact["sha256"]))):
                raise ValueError("A trusted model artifact requires a fixed revision and manifest SHA256")
            parse_ref(self.model_artifact["ref"],"default")
        if self.source_artifact is not None:
            from .artifact_store.repository import parse_ref
            from .artifact_store.source_layout import layout
            binding = self.source_artifact
            if (not isinstance(binding, dict)
                    or set(binding) != {"ref", "sha256", "layout", "file_count", "expanded_bytes"}
                    or not re.fullmatch(r"[0-9a-f]{64}", str(binding["sha256"]))
                    or type(binding["file_count"]) is not int or not 0 < binding["file_count"] <= 250_000
                    or type(binding["expanded_bytes"]) is not int
                    or not 0 < binding["expanded_bytes"] <= MAX_QUANTITY):
                raise ValueError("A native source requires an immutable revision and bounded registered layout")
            parse_ref(binding["ref"], "default")
            layout(binding["layout"])
        for kind, settings in self.qualification.items():
            if not isinstance(settings, dict):
                raise ValueError("Model qualification settings must be an object")
            if kind == "vla":
                if (set(settings) != {"algorithms"} or not isinstance(settings["algorithms"], list)
                        or not settings["algorithms"] or any(not isinstance(key, str) for key in settings["algorithms"])):
                    raise ValueError("VLA qualification must declare its allowed image algorithms")
            else:
                required = {"binding_path", "model_python", "native_python", "native_source"}
                if not required <= set(settings) or set(settings) - required - {"validation_timeout"}:
                    raise ValueError("Native qualification requires fixed image runtime paths")
                for key in required:
                    value = settings[key]
                    if isinstance(value,str) and value.startswith("$model/"):
                        from .artifacts import relative
                        if self.model_artifact is None or key != "binding_path":
                            raise ValueError("Only native binding data may come from a frozen model object")
                        relative(value[7:])
                    if not isinstance(value, str) or not value or ".." in PurePosixPath(value).parts:
                        raise ValueError("Qualification paths must be trusted image locations")
            if not self.resources.gpu_count:
                raise ValueError("Real model qualification requires a GPU profile")
        card_vram = self.resources.gpu_memory_mib
        if self.policy and isinstance(self.policy["topology"], dict):
            topology = self.policy["topology"]
            role = profile_v2.peer_role(topology)
            primary = profile_v2.container_resources(self.resources.to_dict(), topology)
            peer = topology[role + "_resources"]
            card_vram = max(primary["gpu_memory_mib"], peer["gpu_memory_mib"])
            paired_handlers = {"service.native_preflight", "service.native"}
            if topology["adapter"] == "octo-simpler":
                from .artifact_store.simpler_inputs import LAYOUT
                layout_name = LAYOUT
                family_ok = not self.qualification
            elif topology["adapter"] == "pi05-robodojo":
                from .artifact_store import robodojo_inputs
                layout_name = (self.source_artifact or {}).get("layout", "")
                family_ok = (not self.qualification and
                             layout_name in {robodojo_inputs.PREFIX + key for key in robodojo_inputs.FILE_HASHES})
            elif topology["adapter"] in {"maniskill-ppo", "maniskill-rgb-sac"}:
                # The registered ManiSkill revision carries PhysX and robot assets
                # alongside checkpoints in one immutable object revision.
                layout_name = None
                family_ok = not self.qualification
            elif role == "policy":
                paired_handlers.add("service.model_qualification")
                from .artifact_store import robotwin_inputs, source_layout
                family, layouts = {
                    "pi05-robotwin": ("robotwin", robotwin_inputs.INVENTORIES),
                    "pi05-robocasa": ("robocasa", {source_layout.ROBOCASA_EVALUATION}),
                }[topology["adapter"]]
                layout_name = (self.source_artifact or {}).get("layout")
                family_ok = (layout_name in layouts and set(self.qualification) == {family}
                             and self.qualification[family]["binding_path"].startswith("$model/"))
            else:
                paired_handlers.add("service.model_qualification")
                layout_name = "libero-native/libero-vla-default.v1"
                family_ok = self.qualification == {"vla": {"algorithms": [topology["adapter"]]}}
            if (not primary["gpu_memory_mib"] or not self.model_artifact
                    or (self.source_artifact or {}).get("layout") != layout_name or not family_ok
                    or self.image.rsplit("@", 1)[-1] == topology[role + "_image"].rsplit("@", 1)[-1]
                    or set(self.handlers) - paired_handlers):
                raise ValueError("Paired evaluation requires its frozen adapter, inputs and distinct role images")
        if self.external_host is not None:
            if (not isinstance(self.external_host, dict) or "config_path" not in self.external_host
                    or set(self.external_host) - {"config_path", "python"}):
                raise ValueError("External model host requires administrator-owned image configuration")
            for value in self.external_host.values():
                path = PurePosixPath(value) if isinstance(value, str) else None
                if (path is None or not value or path.is_absolute() or ".." in path.parts
                        or str(path) != value or value == "."):
                    raise ValueError("External model host paths must be canonical relative image paths")
        if bool(self.resources.gpu_memory_mib) != bool(self.gpu_class):
            raise ValueError("GPU profiles must declare a matching GPU class")
        if self.gpu_class and self.gpu_class.paired_time_slicing:
            self.paired_vram(self.gpu_class.reserve_mib)
        elif self.gpu_class and card_vram > self.gpu_class.memory_mib:
            raise ValueError("Profile VRAM requirement exceeds its GPU allocation class")

    @classmethod
    def from_dict(cls, value, *, frozen_snapshot=False):
        from . import profile_v2

        row = dict(value)
        schema = row.pop("schema", None)
        if row.pop("policy", None) is not None:
            raise ValueError("Use an explicit profile schema for placement and budgets")
        if schema is not None:
            if schema != profile_v2.SCHEMA:
                raise ValueError("Unknown cluster profile schema")
            required = {"id","image","handlers","resources","topology","budgets","placement","identity"}
            profile_v2.fields(row, required, required | {"command","service_account","gpu_class","qualification",
                                                          "external_host","model_artifact","source_artifact"})
            topology, budgets, placement, identity = (row.pop(k) for k in ("topology","budgets","placement","identity"))
            profile_v2.validate(topology, budgets, placement, identity, frozen=True)
            row.update(identity, wall_seconds=budgets["wall_seconds"],
                       policy={"topology":topology, "budgets":budgets, "placement":placement})
            if row.get("gpu_class") is not None:
                gpu = dict(row["gpu_class"])
                gpu.setdefault("name", row["id"])
                gpu_labels = GPUClass.selectors(gpu["product"], gpu.get("sharing", "exclusive"))
                pool = {**gpu_labels, **gpu.get("node_selector", {})}
                if any(key in pool and pool[key] != val for key,val in placement.get("nodeSelector", {}).items()):
                    raise ValueError("GPU selection conflicts with placement")
                gpu["node_selector"] = {**pool, **placement.get("nodeSelector", {})}
                row["gpu_class"] = gpu
        row["resources"] = Resources.from_dict(row["resources"])
        if not isinstance(row["handlers"], (list,tuple)):
            raise ValueError("Profile handlers must be an array")
        row["handlers"] = tuple(row["handlers"])
        if "command" in row:
            if not isinstance(row["command"], (list,tuple)):
                raise ValueError("Profile command must be an argument array")
            row["command"] = tuple(row["command"])
        if row.get("gpu_class") is not None:
            row["gpu_class"] = GPUClass(**row["gpu_class"])
        return cls(**row, frozen_snapshot=frozen_snapshot)

    def snapshot(self):
        fields = asdict(self)
        if self.gpu_class and self.gpu_class.reserve_mib is None:
            # Existing whole-device profiles must keep their exact snapshot and digest.
            fields["gpu_class"].pop("reserve_mib")
        policy = fields.pop("policy")
        if fields["model_artifact"] is None:
            fields.pop("model_artifact")
        if fields["source_artifact"] is None:
            fields.pop("source_artifact")
        if policy is not None:
            from .profile_v2 import SCHEMA
            fields.pop("wall_seconds")
            fields["schema"] = SCHEMA
            fields["identity"] = {key: fields.pop(key) for key in ("run_as_user","run_as_group","fs_group")}
            fields.update(policy)
        return fields

    def check_source_scratch(self):
        """Check the lower bound for per-job staging. Admission adds the archive, model and task files."""
        if self.source_artifact and self.source_artifact["expanded_bytes"] >= self.resources.ephemeral_storage_mib * 1024**2:
            raise ValueError("Expanded native source exceeds job storage without a fixed input volume")

    def paired_vram(self, reserve_mib):
        """The container requests are additive. The physical device has one reserve."""
        from .profile_v2 import peer_role

        topology = (self.policy or {}).get("topology")
        if not isinstance(topology, dict):
            raise ValueError("Expected a paired v2 profile with two GPU consumers")
        if type(reserve_mib) is not int or reserve_mib <= 0:
            raise ValueError("Provide a positive VRAM reserve in MiB")
        role = peer_role(topology)
        other = topology[role + "_resources"]["gpu_memory_mib"]
        total = self.resources.gpu_memory_mib
        if not self.gpu_class or not 0 < other < total:
            raise ValueError("Single GPU consumers must stay on an exclusive pool. Sharing requires two GPU consumers")
        budget = self.gpu_class.memory_mib
        remainder = budget - total - reserve_mib
        if remainder < 0:
            raise ValueError(f"Combined VRAM demand with reserve exceeds the class budget by {-remainder} MiB")
        return {"budget": budget, "primary": total - other, role: other, "reserve": reserve_mib, "remaining": remainder}

    @property
    def policy_gpu_memory_mib(self):
        from .profile_v2 import policy_vram
        return policy_vram(self.resources.to_dict(), (self.policy or {}).get("topology"))

    def budget(self, key, default):
        return self.policy["budgets"][key] if self.policy else default

    @property
    def sha256(self):
        return document_digest(self.snapshot())


@dataclass(frozen=True)
class ClusterConfiguration:
    namespace: str
    callback_url: str
    profiles: dict[str, ClusterProfile]
    volumes: tuple[Volume, ...]
    input_root: str = "/inputs"
    output_root: str = "/outputs"
    runtime_root: str = "/app"
    controller_input_root: str | None = None
    controller_output_root: str | None = None
    routes: dict[str, str] = field(default_factory=dict)
    api_url: str = "https://kubernetes.default.svc"
    token_path: str | None = "/var/run/secrets/kubernetes.io/serviceaccount/token"
    ca_path: str | None = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
    client_certificate: str | None = None
    client_key: str | None = None
    # Cluster-internal HTTP may be explicitly selected by an administrator. The
    # Kubernetes API itself always verifies TLS and never permits verify=False.
    allow_http_callback: bool = False
    startup_seconds: int = 300
    termination_seconds: int = 30
    dispatch_workers: int | None = None
    labels: dict[str, str] = field(default_factory=dict)
    callback_ca_config_map: str | None = None
    lease_seconds: int = 60
    exit_seconds: int = 60
    finalize_seconds: int = 600
    artifact_backend: str = "pvc"
    input_storage_classes: dict[str, str] = field(default_factory=dict)
    input_staging_mib_per_second: dict[str, int] = field(default_factory=dict)
    generation_publication: dict | None = None
    input_staging_images: dict[str, str] = field(default_factory=dict)
    model_input_claims: dict[str, str] = field(default_factory=dict)
    evaluation_input_replicas: dict[str, dict] = field(default_factory=dict)
    evaluation_warmup_seconds: dict[str, int] = field(default_factory=dict)
    release_model_qualifications: dict[str, dict] = field(default_factory=dict)

    def __post_init__(self):
        dns_label(self.namespace, "Kubernetes namespace")
        if not isinstance(self.release_model_qualifications, dict):
            raise ValueError("Release model qualifications must map registered model IDs to sealed attempts")
        if self.release_model_qualifications and self.artifact_backend != "s3":
            raise ValueError("Released model qualifications require versioned object storage")
        for model_id, selection in self.release_model_qualifications.items():
            if (not isinstance(model_id, str) or not re.fullmatch(r"[a-f0-9]{16}", model_id)
                    or not isinstance(selection, dict) or set(selection) != {"profile_id", "attempt_id", "qualification_sha256"}
                    or not isinstance(selection["profile_id"], str) or selection["profile_id"] not in self.profiles
                    or "service.model_qualification" not in self.profiles[selection["profile_id"]].handlers
                    or not isinstance(selection["qualification_sha256"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", selection["qualification_sha256"])):
                raise ValueError("Invalid model qualification in the release configuration")
            identifier(selection["attempt_id"], "released model qualification attempt")
        from .generation_release import validate_publication
        validate_publication(self.generation_publication, self)
        if not isinstance(self.input_storage_classes, dict):
            raise ValueError("Input storage classes must map profile IDs to storage classes")
        for profile_id, storage_class in self.input_storage_classes.items():
            if self.artifact_backend != "s3" or profile_id not in self.profiles:
                raise ValueError("Input storage classes require a registered object-backed profile")
            if not isinstance(storage_class, str) or len(storage_class) > 253:
                raise ValueError("Invalid input storage class")
            for component in storage_class.split("."):
                dns_label(component, "input storage class")
        if not isinstance(self.model_input_claims, dict):
            raise ValueError("Model input claims must map profile IDs to claim names")
        for profile_id, claim in self.model_input_claims.items():
            profile = self.profiles.get(profile_id)
            if self.artifact_backend != "s3" or profile is None or not profile.model_artifact:
                raise ValueError("Model input claims require a registered object-pinned model")
            dns_label(claim, "model input claim")
        if self.model_input_claims and any(v.name == "published-model" for v in self.volumes):
            raise ValueError("The published-model volume name is reserved for model input claims")
        from .artifact_store.evaluation_inputs import validate_replicas
        validate_replicas(self)
        # Only the site knows which immutable inputs are staged outside the Pod's scratch space.
        for key, profile in self.profiles.items():
            cached_generation = (
                self.generation_publication and self.generation_publication["recipes"]
                and key in self.routes.values() and profile.external_host is None
                and set(profile.handlers) == {"generation.freeze", "cli.generation"}
            )
            if key not in self.evaluation_input_replicas and not cached_generation:
                profile.check_source_scratch()
        from local_platform.native.evaluation_warmup import ADAPTERS
        for profile_id, seconds in self.evaluation_warmup_seconds.items():
            profile = self.profiles.get(profile_id)
            if (self.artifact_backend != "s3" or profile is None or "service.native" not in profile.handlers
                    or ((profile.policy or {}).get("topology") or {}).get("adapter") not in ADAPTERS
                    or type(seconds) is not int or not 1 <= seconds <= 3600):
                raise ValueError("Invalid native evaluation warmup profile or idle timeout")
        if not isinstance(self.input_staging_images, dict):
            raise ValueError("Input staging images must map profile IDs to pinned images")
        for profile_id, image in self.input_staging_images.items():
            if self.artifact_backend != "s3" or profile_id not in self.profiles:
                raise ValueError("Input staging images require a registered object-backed profile")
            if not _pinned_image(image):
                raise ValueError("Input staging image must be pinned by sha256 digest")
        if not isinstance(self.input_staging_mib_per_second, dict):
            raise ValueError("Input staging bandwidth must map profile IDs to rates")
        for profile_id, rate in self.input_staging_mib_per_second.items():
            if self.artifact_backend != "s3" or profile_id not in self.profiles:
                raise ValueError("Input staging bandwidth requires a registered object-backed profile")
            if type(rate) is not int or rate <= 0:
                raise ValueError("Input staging bandwidth must be a positive whole number of MiB/s")
        if self.callback_ca_config_map is not None:
            dns_label(self.callback_ca_config_map, "callback CA ConfigMap")
        _url(self.api_url)
        _url(self.callback_url, allow_http=self.allow_http_callback)
        if not self.profiles or any(key != profile.id for key, profile in self.profiles.items()):
            raise ValueError("Cluster profiles must be indexed by their trusted identity")
        if any(p.model_artifact for p in self.profiles.values()) and self.artifact_backend != "s3":
            raise ValueError("Object-pinned model profiles require object-backed workers")
        if any(p.source_artifact for p in self.profiles.values()) and self.artifact_backend != "s3":
            raise ValueError("Object-pinned source profiles require object-backed workers")
        if self.artifact_backend not in {"pvc","s3"}:
            raise ValueError("Unknown cluster artifact backend")
        if self.artifact_backend == "s3":
            from .models import internal_callbacks
            if not internal_callbacks(self.callback_url) or any(not volume.read_only for volume in self.volumes):
                raise ValueError("Object-backed workers require internal callbacks and private writable data volumes")
            data_roots = [PurePosixPath(p) for p in (self.input_root,self.output_root)]
            if any(PurePosixPath(v.mount_path).is_relative_to(root) or root.is_relative_to(PurePosixPath(v.mount_path))
                   for v in self.volumes for root in data_roots):
                raise ValueError("Object-backed data volumes cannot overlap trusted runtime mounts")
        elif not self.volumes or sum(not volume.read_only for volume in self.volumes) != 1:
            raise ValueError("Cluster execution requires exactly one writable output PVC mapping")
        if (len({v.name for v in self.volumes}) != len(self.volumes)
                or len({v.mount_path for v in self.volumes}) != len(self.volumes)):
            raise ValueError("Cluster volume names and mount points must be distinct")
        for path in (self.input_root, self.output_root, self.runtime_root):
            _absolute(path)
        for path in (self.controller_input_root, self.controller_output_root):
            if path is not None:
                _absolute(path)
                if Path(path).resolve() != Path(path):
                    raise ValueError("Controller PVC roots must be canonical local absolute paths")
        for route, profile_id in self.routes.items():
            identifier(route, "execution route")
            if profile_id not in self.profiles:
                raise ValueError("Execution route references an unknown trusted profile")
        if self.artifact_backend == "pvc" and not any(not volume.read_only and (self.output_root == volume.mount_path
                   or self.output_root.startswith(volume.mount_path + "/")) for volume in self.volumes):
            raise ValueError("Cluster output root must be inside an explicitly writable PVC")
        if self.input_root == self.output_root:
            raise ValueError("Cluster input and output roots must be distinct")
        roots = [PurePosixPath(path) for path in (self.input_root, self.output_root, self.runtime_root)]
        if any(left.is_relative_to(right) or right.is_relative_to(left)
               for index, left in enumerate(roots) for right in roots[index + 1:]):
            raise ValueError("Portable data roots must not shadow immutable runtime code or each other")
        for value in (self.startup_seconds, self.termination_seconds, self.lease_seconds, self.exit_seconds, self.finalize_seconds):
            if type(value) is not int or not 1 <= value <= 3600:
                raise ValueError("Cluster lifecycle timeout must be in 1..3600 seconds")
        if self.dispatch_workers is not None and (type(self.dispatch_workers) is not int or self.dispatch_workers < 1):
            raise ValueError("Controller dispatch_workers must be a positive integer")
        if bool(self.client_certificate) != bool(self.client_key):
            raise ValueError("Kubernetes client certificate and key must be configured together")
        if any(key.startswith("execution.sim-platform.io/") for key in self.labels):
            raise ValueError("Deployment labels cannot override attempt ownership labels")

    def immutable_input_identity(self, profile):
        """Identify worker inputs whose bytes and deployment paths are fixed."""
        if self.artifact_backend != "s3" or self.volumes or profile.external_host is not None:
            return None
        return document_digest([profile.sha256, self.namespace, self.runtime_root, self.input_root, self.output_root])

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict) or value.get("schema") != "sim-platform-cluster.v1":
            raise ValueError("Unsupported administrator cluster configuration")
        fields = dict(value)
        fields.pop("schema")
        profiles = {}
        for row in fields.pop("profiles"):
            profile = ClusterProfile.from_dict(row)
            if profile.id in profiles:
                raise ValueError("Duplicate trusted cluster profile")
            profiles[profile.id] = profile
        fields["profiles"] = profiles
        fields["volumes"] = tuple(Volume(**row) for row in fields["volumes"])
        return cls(**fields)

    @classmethod
    def load(cls, path):
        path = Path(path)
        if path.stat().st_size > 256 * 1024:
            raise ValueError("Cluster configuration exceeds its size budget")
        return cls.from_dict(json.loads(path.read_text()))
