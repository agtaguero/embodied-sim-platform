"""Interpret frozen model inputs and native asset receipts without probing installations."""
import hashlib
import json
from pathlib import Path

from fastapi import HTTPException

from local_platform.evaluation.comparison.service import _hash
from local_platform.vla.catalog import MODELS


def model_display(namespace, preflight, ids, configurations, checkpoint_id):
    model = preflight.get("model", {})
    binding = preflight.get("binding", {})
    name = binding.get("model_name") or preflight.get("policy", {}).get("name") or model.get("name")
    revisions = []
    if namespace == "libero":
        name = MODELS.get(model.get("vla_key"), {}).get("name")
        revisions = [preflight.get("admission", {}).get("weights_sha256")]
    elif namespace == "robodojo":
        if all(key.startswith("robodojo-pi05-seed") for key in ids):
            name = "RoboDojo π0.5 · 训练种子 " + "、".join(key.removeprefix("robodojo-pi05-seed") for key in ids)
        revisions = [v.get("sha256") for v in preflight.get("checkpoints", {}).values()]
        revisions = revisions or [preflight.get("checkpoint_sha256")]
    elif checkpoint_id:
        revisions = [binding.get("binding", {}).get("checkpoint_revision") or
                     binding.get("binding", {}).get("checkpoint_manifest_sha256")]
    else:
        if namespace == "maniskill" and all(key.startswith("maniskill-ppo.") for key in ids):
            name = ("ManiSkill PPO · " + configurations[0]["task_id"] if len(ids) == 1 else
                    f"ManiSkill PPO · {len(ids)} 个检查点")
        revisions = [v.get("revision") for v in preflight.get("models", {}).get("checkpoints", {}).values()]
        revisions = revisions or [row["checkpoint_sha256"] for row in configurations if row.get("checkpoint_sha256")]
        revisions = revisions or [model.get("sha256") or preflight.get("models", {}).get("package", {}).get("sha256")]
    return {"model_name": name or ", ".join(ids), "checkpoint_versions": list(dict.fromkeys(v for v in revisions if v))}


def libero_implementation(preflight):
    """Only the selected dynamic adapter and its model specifications belong to the subject."""
    definition = MODELS.get(preflight.get("model", {}).get("vla_key"), {})
    policy_files = set()
    if definition:
        policy_files.add(f"local_platform/vla/{definition['module']}.py")
        policy_files.update(f"config/runtime-specs/{definition['runtime']}/{filename}"
                            for filename in ("source.json", "checkpoint.json", "upstream-model-metadata.json"))
    files = preflight.get("implementation", {})
    return ({path: identity for path, identity in files.items() if path not in policy_files},
            {path: identity for path, identity in files.items() if path in policy_files})


def robocasa_asset_proof(preflight, record, directory, files):
    """Bind execution-time byte verification to this seed, invocation and sealed native result."""
    stream = record["stream"]
    seed = str(stream["eval_seed"])
    native = preflight.get("native", {}).get(seed, {})
    assets = native.get("assets", {})
    content = assets.get("content_digest")
    if not _hash(content):
        return None
    if preflight.get("asset_scope") != "pinned_manifest":
        if assets.get("assets_verified") is True:
            return {"source": "preflight", "content_digest": content}
        return None
    result = record["result"] or {}
    latest = record["latest"]
    ref = result.get("artifacts", {}).get("native_result", {})
    run_id = latest.get("run_id")
    size = ref.get("size_bytes")
    if (not directory or not run_id or Path(run_id).name != run_id or run_id in (".", "..")
            or latest.get("status") != "succeeded" or latest.get("run_deleted") or result.get("status") != "completed"
            or not _hash(assets.get("manifest_sha256")) or not _hash(ref.get("sha256"))
            or type(size) is not int or not 0 < size <= 16 * 1024**2):
        return None
    member = Path("runs", run_id, "native", "native-result.json")
    recorded = Path(ref.get("path", ""))
    if not recorded.is_absolute() or ".." in recorded.parts or recorded.parts[-4:] != member.parts:
        return None
    path = Path(directory) / member
    try:
        if files is not None and not files.hydrate(path, max_bytes=size):
            return None
        if not path.is_file() or path.resolve() != path or path.stat().st_size != size:
            return None
        with path.open("rb") as handle:
            raw = handle.read(size + 1)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != ref["sha256"]:
            return None
        document = json.loads(raw)
    except (FileNotFoundError, ValueError, RecursionError):
        # A missing or unverified receipt affects only this invocation.
        return None
    except OSError as exc:
        raise HTTPException(503, "暂时无法读取 RoboCasa 原生结果", headers={"Retry-After": "2"}) from exc
    invocation = {key: stream[key] for key in ("tasks", "split", "eval_seed")}
    expected = {**native, "assets": {**assets, "assets_verified": True}}
    if (not isinstance(document, dict) or document.get("schema") != "robocasa-native-sequence-result.v1"
            or document.get("invocation") != invocation or document.get("runtime_identities") != expected
            or not _hash(preflight.get("binding", {}).get("identity_sha256"))
            or document.get("model_identity") != preflight["binding"]["identity_sha256"]):
        return None
    return {"source": "native_result", "content_digest": content, "manifest_sha256": assets["manifest_sha256"],
            "native_result_sha256": ref["sha256"], "run_id": run_id}
