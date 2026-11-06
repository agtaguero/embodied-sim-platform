"""Bounded policy RNG evidence at native episode boundaries; no pickle loads."""
import hashlib
import json
import os
from pathlib import Path

LIMIT = 256 * 1024
SCHEMA = "libero-benchmark-policy-rng.v1"


def binding(policy):
    protocol = policy["model_identity"]["protocol"]
    return {"profile_id": protocol["protocol_execution"]["profile_id"], "task_id": protocol["task_id"],
            "seed": protocol["seed"], "model_manifest_sha256": policy["model_identity"]["model_manifest_sha256"],
            "weights_sha256": policy["model_identity"]["weights_sha256"],
            "algorithm": policy["integration_plan"]["algorithm"]}


def ready_evidence(policy, directory, restore=None):
    return {"schema": SCHEMA, "binding": binding(policy), "directory": directory,
            "restored": restore is not None, "restore_sha256": restore["sha256"] if restore else None}


def read(path, expected_binding, episode_id=None):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
        raise ValueError("Policy RNG checkpoint is missing or exceeds its bounded size")
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    value = json.loads(raw)
    if len(raw) > LIMIT or value.get("schema") != SCHEMA or value.get("binding") != expected_binding or not isinstance(value.get("state"), dict):
        raise ValueError("Policy RNG checkpoint differs from the frozen model/task identity")
    if episode_id is not None and value.get("episode_id") != episode_id:
        raise ValueError("Policy RNG checkpoint belongs to another episode")
    return raw


def capture(policy, episode_id, output):
    root = Path(policy.get("benchmark_rng_directory", ""))
    if not root.is_absolute() or root.is_symlink() or not episode_id.startswith("case-") or "/" in episode_id:
        raise ValueError("Policy RNG checkpoint directory or episode identity is invalid")
    expected = binding(policy)
    raw = read(root / (episode_id + ".json"), expected, episode_id)
    target = Path(output) / "policy-rng.json"
    with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(raw)
    return {"path": target.name, "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw),
            "schema": SCHEMA, "binding": expected, "episode_id": episode_id}


def verify(metadata, directory, expected_binding, episode_id):
    if not isinstance(metadata, dict) or metadata.get("path") != "policy-rng.json" or metadata.get("schema") != SCHEMA or metadata.get("binding") != expected_binding:
        raise ValueError("Completed benchmark episode lacks matching policy RNG evidence")
    if metadata.get("episode_id") != episode_id:
        raise ValueError("Policy RNG evidence names another episode")
    raw = read(Path(directory) / metadata["path"], expected_binding, episode_id)
    if hashlib.sha256(raw).hexdigest() != metadata.get("sha256") or len(raw) != metadata.get("size_bytes"):
        raise ValueError("Completed benchmark policy RNG checkpoint changed")
