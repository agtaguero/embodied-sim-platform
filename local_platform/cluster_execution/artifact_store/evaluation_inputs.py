"""Bind published evaluation directories to the exact object versions verified at installation."""
import json
import os
from pathlib import Path
import re
import time

from local_platform.native.input_stamp import replica_seal

from ..artifacts import digest, ordinary
from ..models import dns_label


MODEL_RECEIPT = "verified-evaluation-model.json"


def validate_replicas(config):
    if not isinstance(config.evaluation_input_replicas, dict):
        raise ValueError("Evaluation replicas must be indexed by execution profile")
    environments = None
    for name, replica in config.evaluation_input_replicas.items():
        profile = config.profiles.get(name)
        if config.artifact_backend != "s3" or profile is None or not isinstance(replica, dict):
            raise ValueError("Evaluation replicas require a registered object-backed profile")
        if not set(profile.handlers) <= {"service.native", "service.native_preflight",
                                         "service.model_qualification", "service.native_catalog"}:
            if environments is None:
                from ..environment_routes import source_replica_profiles
                environments = source_replica_profiles(config)
            if name not in environments:
                raise ValueError("Evaluation replicas require a native evaluation or scoped environment profile")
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


def qualified_model_paths(mount, rows, runtime_root):
    """Match the complete qualification inventory to the same published, read-only artifact."""
    directory = Path(mount["mount_root"])
    receipt_path = directory.parent / MODEL_RECEIPT
    if not receipt_path.exists():
        return set()  # Older initializers and per-job staged inputs require a fresh byte scan.
    if (directory.resolve(strict=True) != directory or receipt_path.is_symlink() or not receipt_path.is_file()
            or receipt_path.stat().st_size > 4096 or not os.statvfs(receipt_path).f_flag & os.ST_RDONLY
            or not os.statvfs(directory).f_flag & os.ST_RDONLY):
        raise ValueError("Model verification receipt requires its original read-only mounts")
    binding = {key: mount[key] for key in ("ref", "sha256", "content_sha256", "size_bytes")}
    expected = {"directory": str(directory), "binding": binding,
                "seal": replica_seal(directory, "model", binding, str(runtime_root))}
    if json.loads(receipt_path.read_bytes()) != expected:
        raise ValueError("Qualified checkpoint differs from the verified model replica")

    inventory = []
    paths = set()
    for row in rows:
        path = Path(row["path"])
        if path.is_relative_to(directory):
            name = str(path.relative_to(directory))
            if path in paths or ordinary(directory, name) != path:
                raise ValueError("Qualification has a duplicate or invalid model path")
            paths.add(path)
            inventory.append({"path": name, "size_bytes": row["size_bytes"], "sha256": row["sha256"]})
    inventory.sort(key=lambda item: item["path"])
    if (sum(item["size_bytes"] for item in inventory) != binding["size_bytes"]
            or digest(inventory) != binding["content_sha256"]):
        return set()  # Some native qualifiers attest only the subset consumed by that model.
    return paths
