"""Freeze portable execution inputs into a single project-scoped object revision."""

import hashlib
from pathlib import Path

from ..artifacts import (
    INPUT_SCHEMA,
    MANIFEST_FILE,
    MAX_MANIFEST_BYTES,
    OBJECT_SCHEMA,
    canonical,
    digest,
    file_identity,
    relative,
)
from .materialize import import_files
from .storage import MIB


def freeze_inputs(store, inputs, invocation, *, storage_mib):
    files = []
    sources = {}
    for name, source in sorted(inputs.items()):
        name = relative(name)
        item = (
            {"size_bytes": len(source), "sha256": hashlib.sha256(source).hexdigest()}
            if isinstance(source, bytes)
            else file_identity(Path(source))
        )
        files.append({"path": name, **item})
        sources["files/" + name] = source
    inventory = digest(files)
    raw = canonical({"schema": INPUT_SCHEMA, "files": files, "sha256": inventory})
    if len(raw) > MAX_MANIFEST_BYTES or len(raw) + sum(f["size_bytes"] for f in files) >= storage_mib * MIB:
        raise ValueError("Frozen inputs exceed the execution storage budget")
    sources[MANIFEST_FILE] = raw
    uploaded = import_files(
        store, "default", "input-staging", "inputs:" + inventory, sources, metadata={"type": "worker-inputs"}
    )
    revision = store.resolve("default", uploaded["ref"])
    return {
        "schema": OBJECT_SCHEMA,
        "artifact_ref": uploaded["ref"],
        "artifact_manifest_sha256": revision["sha256"],
        "input_manifest_sha256": inventory,
        "input_subdirectory": "bundle",
        "invocation": invocation,
        "inputs": {"path": MANIFEST_FILE, "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()},
    }


def validate_bundle(store, payload, storage_mib, model_artifact=None, source_artifact=None, *, fixed_on_volume=False):
    if (
        not isinstance(payload, dict)
        or set(payload) - {"model_inputs", "source_inputs"}
        != {
            "schema",
            "artifact_ref",
            "artifact_manifest_sha256",
            "input_manifest_sha256",
            "input_subdirectory",
            "invocation",
            "inputs",
        }
        or payload["schema"] != OBJECT_SCHEMA
        or payload["input_subdirectory"] != "bundle"
        or not isinstance(payload["invocation"], dict)
    ):
        raise ValueError("Object-backed tasks require an immutable portable input bundle")
    revision = store.resolve("default", payload["artifact_ref"])
    if revision["sha256"] != payload["artifact_manifest_sha256"]:
        raise ValueError("Object-backed task input manifest differs from its fixed revision")
    files = []
    descriptor = None
    size = 0
    for f in revision["files"]:
        size += f["size_bytes"]
        identity = {k: f[k] for k in ("sha256", "size_bytes")}
        if f["path"] == MANIFEST_FILE:
            descriptor = {"path": MANIFEST_FILE, **identity}
        elif f["path"].startswith("files/"):
            files.append({"path": relative(f["path"][6:]), **identity})
        else:
            raise ValueError("Unknown object in portable input bundle")
    if (
        not descriptor
        or not 0 < descriptor["size_bytes"] <= MAX_MANIFEST_BYTES
        or descriptor != payload["inputs"]
        or digest(files) != payload["input_manifest_sha256"]
        or size >= storage_mib * MIB
    ):
        raise ValueError("Portable input inventory, descriptor or storage budget differs from the revision")
    bound = None
    if model_artifact is not None:
        model = store.resolve("default", model_artifact["ref"])
        if model["sha256"] != model_artifact["sha256"] or not model["files"]:
            raise ValueError("Model asset differs from the administrator's immutable revision")
        content = [{k: f[k] for k in ("path", "sha256", "size_bytes")} for f in model["files"]]
        model_bytes = sum(f["size_bytes"] for f in content)
        if not fixed_on_volume and size + model_bytes >= storage_mib * MIB:
            raise ValueError("Frozen model and task inputs exceed the Pod storage budget")
        bound = {**model_artifact, "content_sha256": digest(content), "size_bytes": model_bytes}
    if "model_inputs" in payload and (bound is None or payload["model_inputs"] != bound):
        raise ValueError("The task cannot replace administrator-owned model input identities")
    validated = {**payload, "model_inputs": bound} if bound else payload
    if source_artifact is None:
        if "source_inputs" in payload:
            raise ValueError("The task cannot attach an unregistered native source")
        return validated
    from .source_layout import ARCHIVE
    source = store.resolve("default", source_artifact["ref"])
    if source["sha256"] != source_artifact["sha256"] or [f["path"] for f in source["files"]] != [ARCHIVE]:
        raise ValueError("Native source differs from its registered archive revision")
    entry = source["files"][0]
    required = size + (bound["size_bytes"] if bound else 0) + entry["size_bytes"] + source_artifact["expanded_bytes"]
    if not fixed_on_volume and required >= storage_mib * MIB:
        raise ValueError("Native archive, expanded sources and other inputs exceed Pod storage")
    inventory = [{k: entry[k] for k in ("path", "sha256", "size_bytes")}]
    fixed = {**source_artifact, "size_bytes": entry["size_bytes"], "content_sha256": digest(inventory)}
    if "source_inputs" in payload and payload["source_inputs"] != fixed:
        raise ValueError("The task cannot replace administrator-owned native source identities")
    return {**validated, "source_inputs": fixed}
