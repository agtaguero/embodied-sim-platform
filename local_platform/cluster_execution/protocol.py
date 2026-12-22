"""Trusted task specifications and worker callbacks shared by the two control-plane entry points."""
from __future__ import annotations

import json

from local_platform.execution_capacity.resources import Resources
from .gpu_placement import physical_gpu_id
from .models import AttemptFenced, canonical_json


class AttemptProtocol:
    def __init__(self, store, configuration, *, lookup_recipe=None):
        self.store = store
        self.configuration = configuration
        self.lookup_recipe = lookup_recipe
        self.artifacts = None
        self.release_qualification_binding = None

    def configured_snapshot(self):
        return {"backend": "kubernetes", "namespace": self.configuration.namespace,
                "profiles": [{"id": p.id, "profile_sha256": p.sha256, "image": p.image,
                              "handlers": list(p.handlers), "resources": p.resources.to_dict()}
                             for p in self.configuration.profiles.values()]}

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

    def frozen_request(self, *, handler, payload, profile_id):
        profile = self._profile(profile_id)
        if handler not in profile.handlers:
            raise ValueError("Handler is not authorized by the trusted execution profile")
        invocation = payload.get("invocation", {})
        if not isinstance(invocation, dict):
            raise ValueError("Execution invocation must be an object")
        # The Pod renderer and worker select prewarming by key presence.
        if "warmup" in invocation:
            requested = invocation["warmup"]
            seconds = self.configuration.evaluation_warmup_seconds.get(profile.id)
            if (handler != "service.native" or seconds is None or not isinstance(requested, dict)
                    or type(requested.get("idle_seconds")) is not int or requested != {"idle_seconds": seconds}):
                raise ValueError("This profile does not admit the requested evaluation warmup")
        from .artifacts import OBJECT_SCHEMA
        if self.configuration.artifact_backend == "s3" or payload.get("schema") == OBJECT_SCHEMA:
            from .artifact_store.bundles import validate_bundle
            if self.configuration.artifact_backend != "s3" or self.artifacts is None:
                raise ValueError("The selected deployment has no worker object backend")
            from .generation_release import require_publication, worker_binding
            prepared = worker_binding(
                self.configuration, profile, handler, payload.get("invocation", {}), lookup_recipe=self.lookup_recipe
            )
            if "prepared_generation" in payload:
                if not prepared or payload["prepared_generation"] != prepared:
                    raise ValueError("The request cannot replace the administrator's prepared input binding")
                payload = {k: v for k, v in payload.items() if k != "prepared_generation"}
            payload = validate_bundle(self.artifacts, payload, profile.resources.ephemeral_storage_mib,
                                      profile.model_artifact, profile.source_artifact, fixed_on_volume=bool(prepared or self.configuration.evaluation_input_replicas.get(profile.id)))
            if prepared:
                if handler == "cli.generation":
                    require_publication(self, profile, prepared)
                payload = {**payload, "prepared_generation": prepared}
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
        return {**({"profile_snapshot": profile.snapshot()} if profile.policy else {}),
                   "profile_id": profile.id, "profile_sha256": profile.sha256, "image_digest": profile.image,
                   "handler": handler, "payload": payload, "requirements": profile.resources.to_dict(),
                   "callback_url": self.configuration.callback_url.rstrip("/"), "deadline_seconds": profile.wall_seconds}

    @staticmethod
    def _validate_evidence(attempt, evidence, *, pool_mib=0):
        from .profile_v2 import container_resources, paired_topology, peer_role

        envelope = attempt["envelope"]
        topology = paired_topology(envelope)
        primary = container_resources(envelope["requirements"], topology)
        gpu_class = (envelope.get("profile_snapshot") or {}).get("gpu_class") or {}
        pool_mib = gpu_class.get("memory_mib", pool_mib)
        AttemptProtocol._validate_container(primary, envelope["image_digest"], evidence, pool_mib=pool_mib)
        role = peer_role(topology) if topology else None
        if set(evidence) & {"policy", "simulator"} != ({role} if role else set()):
            raise AttemptFenced("Worker bootstrap differs from the paired topology")
        if role:
            peer = evidence.get(role)
            AttemptProtocol._validate_container(topology[role + "_resources"], topology[role + "_image"], peer,
                                                pool_mib=pool_mib)
            if gpu_class.get("sharing") == "paired-time-slicing":
                AttemptProtocol._validate_shared_gpu(envelope, evidence, peer)
            elif {x.lower() for x in evidence["cuda_visible_uuids"]} & {x.lower() for x in peer["cuda_visible_uuids"]}:
                raise AttemptFenced("Paired containers must receive disjoint exclusive GPUs")

    @staticmethod
    def _validate_shared_gpu(envelope, primary, peer):
        from .configuration import ClusterProfile

        # Never take sharing mode or the reserve from the bootstrap. Both parties
        # attest before the start callback releases either native computation.
        try:
            profile = ClusterProfile.from_dict(envelope["profile_snapshot"], frozen_snapshot=True)
        except (KeyError, TypeError, ValueError) as exc:
            raise AttemptFenced("Invalid shared GPU profile") from exc
        if (profile.sha256 != envelope["profile_sha256"] or profile.resources.to_dict() != envelope["requirements"]
                or profile.image != envelope["image_digest"]):
            raise AttemptFenced("Shared GPU reservation differs from the frozen profile")
        first, second = primary["gpu_devices"][0], peer["gpu_devices"][0]
        if first["uuid"].lower() != second["uuid"].lower():
            raise AttemptFenced("Paired time-slicing requires the same complete physical GPU UUID")
        required = profile.resources.gpu_memory_mib + profile.gpu_class.reserve_mib
        total = first["memory_total_mib"]
        if (total != second["memory_total_mib"] or total < profile.gpu_class.memory_mib
                or any(not required <= part["memory_free_mib"] <= total for part in (first, second))):
            raise AttemptFenced("Shared GPU VRAM does not cover both consumers and the reserve")

    @staticmethod
    def _validate_container(resources, image, evidence, *, pool_mib=0):
        AttemptProtocol._validate_allocation(resources, evidence)
        if any(device["memory_total_mib"] < pool_mib for device in evidence["gpu_devices"]):
            raise AttemptFenced("Assigned GPU is smaller than the frozen GPU class")
        if evidence.get("image_digest") != image:
            raise AttemptFenced("Worker image identity differs from the frozen execution profile")

    @staticmethod
    def _validate_allocation(resources, evidence):
        """Check measured resources only. A business attempt also requires the frozen image and topology."""
        if not isinstance(evidence, dict) or evidence.get("schema") != "sim-platform-bootstrap.v1":
            raise AttemptFenced("Worker supplied no current resource bootstrap evidence")
        requirements = Resources.from_dict(resources)
        def numeric(key):
            value = evidence.get(key)
            if type(value) not in {int, float} or not 0 < value < float("inf"):
                raise AttemptFenced("Worker resource bound is missing or non-finite: " + key)
            return value
        if (numeric("cpu_slots") < requirements.cpu_slots
                or not requirements.cpu_slots <= numeric("cpu_quota_slots") <= requirements.cpu_slots + .001
                or not requirements.memory_mib <= numeric("memory_limit_mib") <= requirements.memory_mib + 1):
            raise AttemptFenced("Worker cgroup CPU/RAM bounds differ from the reserved profile")
        devices, visible = evidence.get("gpu_devices"), evidence.get("cuda_visible_uuids")
        if not isinstance(devices, list) or not isinstance(visible, list) or len(devices) != requirements.gpu_count:
            raise AttemptFenced("Worker device count differs from its whole-GPU reservation")
        if not requirements.gpu_count:
            if visible:
                raise AttemptFenced("CPU worker unexpectedly exposes CUDA devices")
        else:
            device = devices[0]
            if (not isinstance(device, dict) or visible != [device.get("uuid")]
                    or type(device.get("memory_total_mib")) is not int or type(device.get("memory_free_mib")) is not int
                    or not requirements.gpu_memory_mib <= device["memory_free_mib"] <= device["memory_total_mib"]):
                raise AttemptFenced("Assigned GPU has insufficient VRAM or inconsistent visible identity")
            physical_gpu_id(device.get("uuid"))

    def start_worker(self, attempt_id, *, fencing_token, pod_uid, token, evidence):
        attempt = self.store.authenticate(attempt_id, fencing_token=fencing_token, token=token)
        envelope = attempt["envelope"]
        pool_mib = 0
        if (self.configuration is not None and not envelope.get("profile_snapshot")
                and envelope["requirements"].get("gpu_memory_mib")):
            # Requests without a snapshot bind their pool by profile digest only.
            try:
                profile = self._profile(envelope["profile_id"])
            except ValueError as exc:
                raise AttemptFenced("Frozen GPU profile is no longer configured") from exc
            if profile.sha256 != envelope["profile_sha256"] or profile.gpu_class is None:
                raise AttemptFenced("Frozen GPU profile changed before worker start")
            pool_mib = profile.gpu_class.memory_mib
        self._validate_evidence(attempt, evidence, pool_mib=pool_mib)
        value = self.store.start_worker(attempt_id, fencing_token=fencing_token, pod_uid=pod_uid,
                                        token=token, evidence=evidence)
        return {**value, "accepted": True}

    def heartbeat(self, attempt_id, *, fencing_token, pod_uid, token, evidence=None):
        if isinstance(evidence, dict) and "qualification" in evidence:
            attempt = self.store.authenticate(attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token)
            proof = evidence["qualification"]
            if not isinstance(proof, dict) or set(proof) != {"model_id", "qualification_sha256"}:
                raise AttemptFenced("Invalid model qualification authorization request")
            envelope = attempt["envelope"]
            model_id = proof["model_id"]
            if not isinstance(model_id, str):
                raise AttemptFenced("Invalid registered model identity")
            selection = getattr(self.configuration, "release_model_qualifications", {}).get(model_id)
            if selection:
                profile = self.configuration.profiles[selection["profile_id"]]
                if (self.release_qualification_binding is None or proof["qualification_sha256"] != selection["qualification_sha256"]
                        or (profile.id, profile.sha256, profile.image) !=
                        (envelope["profile_id"], envelope["profile_sha256"], envelope["image_digest"])):
                    raise AttemptFenced("Worker requested a model qualification outside its release profile")
                self.release_qualification_binding(model_id, profile)
            else:
                self.store.verify_qualification(**proof, profile_sha256=envelope["profile_sha256"], image_digest=envelope["image_digest"])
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
