"""Read pinned MimicGen preparation records after a runtime-root move."""
import hashlib
import json
import os
from pathlib import Path

from local_platform.data_assets.dataset import read_json
from local_platform.native.content import digest, safe_path
from ..robocasa_sources import manifest_asset_path


def prepared_input(root, task, official):
    """Check the exact registered bytes before interpreting historical paths."""
    path = safe_path(root, task["input_provenance"])
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != task["input_provenance_sha256"]:
        raise ValueError("MimicGen adapted source provenance file differs")
    record = json.loads(raw)
    if record["source_identity"] == official:
        return record, root

    relative = Path(task["input_provenance"])
    registered = Path(record["provenance_path"])
    if (not registered.is_absolute() or ".." in registered.parts
            or registered.parts[-len(relative.parts):] != relative.parts):
        raise ValueError("Native provenance does not identify its registered preparation path")
    original = registered.parents[len(relative.parts) - 1]
    source = official["source"]
    demo = Path(".local-data/source-replay") / source["id"]
    hdf5 = relative.with_name("source.hdf5")
    if (original == root or official["directory"] != str(root / demo)
            or record["hdf5_path"] != str(original / hdf5)):
        raise ValueError("Official source and HDF5 have different registered installation roots")

    # The source index is independently pinned by the recipe. Reconstruct the
    # old digest from current resolved files, never by reading the old location.
    index = read_json(safe_path(root, str(demo / "manifest.json")))["index"]
    if digest(index) != source["source_index_sha256"]:
        raise ValueError("Relocated demonstrations differ from the pinned source index")
    bindings = []
    for item in index["assets"]:
        asset = manifest_asset_path(os.path.normpath(item["path"]), root)
        location = asset.resolve(strict=True).relative_to(root)
        bindings.append({"path": item["path"], "sha256": item["sha256"],
                         "resolved_path": str(original / location)})
    reconstructed = {**official, "directory": str(original / demo), "asset_bindings_sha256": digest(bindings)}
    if record["source_identity"] != reconstructed:
        raise ValueError("Relocated demonstrations differ from their pinned original source identity")
    return {**record, "source_identity": official, "hdf5_path": str(root / hdf5),
            "provenance_path": str(path)}, original
