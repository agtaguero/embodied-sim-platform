"""Versioned, bounded contracts shared by the controller and Pod workers."""
from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import re
from urllib.parse import urlsplit

from local_platform.execution_errors import AttemptConflict as AttemptConflict, AttemptFenced, ClusterExecutionError


SCHEMA = "sim-platform-job.v1"
POD_FINALIZER = "execution.sim-platform.io/observed-termination"
JOB_FINALIZER = "execution.sim-platform.io/observed-attempt"
MAX_DOCUMENT_BYTES = 512 * 1024
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_HANDLER = re.compile(r"[a-z][a-z0-9_.-]{0,95}\Z")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def resource_quantity(value):
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([a-zA-Z]*)", str(value))
    if not match:
        raise ValueError("Unsupported Kubernetes resource quantity")
    number, suffix = Decimal(match[1]), match[2]
    factors = {"": 1, "m": Decimal(".001"), "k": 1000, "K": 1000, "M": 1000**2,
               "G": 1000**3, "T": 1000**4, "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4}
    if suffix not in factors:
        raise ValueError("Unsupported Kubernetes resource quantity suffix")
    return number * factors[suffix]


def internal_callbacks(url):
    return urlsplit(url).path.rstrip("/") == "/internal/v1"


class ResultConflict(AttemptFenced):
    """An authenticated worker replayed its completion with different bytes."""


class PodAlreadyBound(AttemptFenced):
    """Another Pod owns the attempt's execution grant."""


class ObservationPending(ClusterExecutionError):
    """A valid bootstrap identity is waiting for the orchestrator's live Pod observation."""


class ClusterUnavailable(ClusterExecutionError):
    """Cluster state is unavailable; do not fall back to local execution."""


def canonical_json(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("Cluster execution document exceeds its byte budget")
    return raw


def document_digest(value):
    return hashlib.sha256(canonical_json(value)).hexdigest()


def identifier(value, name="identifier"):
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"Invalid execution {name}")
    return value


def handler_name(value):
    if not isinstance(value, str) or not _HANDLER.fullmatch(value):
        raise ValueError("Invalid trusted execution handler")
    return value


def dns_label(value, name="Kubernetes name"):
    if not isinstance(value, str) or not _DNS_LABEL.fullmatch(value):
        raise ValueError(f"Invalid {name}")
    return value


def validate_envelope(value):
    """Validate transport shape, not qualification or administrator authority."""
    from local_platform.execution_capacity.resources import Resources

    expected = {"schema", "scope", "run_id", "attempt_id", "fencing_token", "profile_id",
                "profile_sha256", "image_digest", "handler", "payload", "requirements",
                "callback_url", "deadline_seconds", "request_sha256"}
    if isinstance(value, dict) and "profile_snapshot" in value:
        from .configuration import ClusterProfile
        profile = ClusterProfile.from_dict(value["profile_snapshot"], frozen_snapshot=True)
        if (not profile.policy or profile.sha256 != value.get("profile_sha256") or profile.id != value.get("profile_id")
                or profile.image != value.get("image_digest") or value.get("handler") not in profile.handlers
                or profile.resources.to_dict() != value.get("requirements") or profile.wall_seconds != value.get("deadline_seconds")):
            raise ValueError("Worker envelope differs from the frozen profile")
        expected.add("profile_snapshot")
    if not isinstance(value, dict) or set(value) != expected or value["schema"] != SCHEMA:
        raise ValueError("Unsupported cluster execution envelope")
    for name in ("scope", "run_id", "attempt_id", "profile_id"):
        identifier(value[name], name)
    handler_name(value["handler"])
    if type(value["fencing_token"]) is not int or value["fencing_token"] < 1:
        raise ValueError("Invalid execution fencing token")
    if type(value["deadline_seconds"]) is not int or not 1 <= value["deadline_seconds"] <= 604800:
        raise ValueError("Invalid execution deadline")
    if not isinstance(value["payload"], dict):
        raise ValueError("Execution payload must be an object")
    Resources.from_dict(value["requirements"])
    for key in ("profile_sha256", "request_sha256"):
        if not isinstance(value[key], str) or not re.fullmatch(r"[0-9a-f]{64}", value[key]):
            raise ValueError(f"Invalid {key}")
    if not isinstance(value["image_digest"], str) or not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", value["image_digest"]):
        raise ValueError("Execution image must be pinned by sha256 digest")
    canonical_json(value)
    return value
