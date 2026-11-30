"""Bind published evaluation directories to the exact object versions verified at installation."""
import os
import re
import time

from local_platform.native.input_stamp import replica_seal

from ..artifacts import ordinary
from ..models import dns_label


def validate_replicas(config):
    if not isinstance(config.evaluation_input_replicas, dict):
        raise ValueError("Evaluation replicas must be indexed by execution profile")
    for name, replica in config.evaluation_input_replicas.items():
        profile = config.profiles.get(name)
        if config.artifact_backend != "s3" or profile is None or not isinstance(replica, dict):
            raise ValueError("Evaluation replicas require a registered object-backed profile")
        if not set(profile.handlers) <= {"service.native", "service.native_preflight",
                                         "service.model_qualification", "service.native_catalog"}:
            raise ValueError("Evaluation input replicas require a native evaluation profile")
        areas = {area for area in ("source", "model") if getattr(profile, area + "_artifact")}
        fields = areas | ({"claim"} if "source" in areas else set())
        if not areas or set(replica) != fields or any(
                not isinstance(replica[a], str) or not re.fullmatch(r"[0-9a-f]{64}", replica[a]) for a in areas):
            raise ValueError("Evaluation replicas must seal every registered fixed input")
        if "model" in areas and name not in config.model_input_claims:
            raise ValueError("Sealed evaluation weights require a read-only model claim")
        if "source" in areas:
            dns_label(replica["claim"], "evaluation source claim")
            if any(v.name == "published-source" for v in config.volumes):
                raise ValueError("The published-source volume name is reserved")


def verify_replicas(root, payload, seals, deadline):
    areas = {area for area in ("source", "model") if payload.get(area + "_inputs")}
    if not areas or not isinstance(seals, dict) or set(seals) != areas:
        raise ValueError("Evaluation replicas differ from the frozen input areas")
    for area in sorted(areas):
        directory = ordinary(root, area)
        if not os.statvfs(directory).f_flag & os.ST_RDONLY:
            raise ValueError("Published evaluation inputs must be mounted read-only")
        seal = replica_seal(directory, area, payload[area + "_inputs"], os.environ["SIM_PLATFORM_RUNTIME_ROOT"])
        if seal != seals[area]:
            raise ValueError("Published evaluation input differs from its verified object or filesystem identity")
        if time.monotonic() >= deadline:
            raise TimeoutError("Startup deadline expired checking evaluation inputs")
