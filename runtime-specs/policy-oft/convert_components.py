"""Convert the two official OFT state dictionaries using restricted Torch loading.

Run with Torch >= 2.6, never with the older inference runtime. Only exact
published LFS objects are accepted. No fallback to unrestricted pickle exists.
"""
from __future__ import annotations

import argparse
from collections import OrderedDict
import hashlib
import json
from pathlib import Path


REPOSITORY = "moojink/openvla-7b-oft-finetuned-libero-10"
REVISION = "95220f9a3421a7ff12d4218e73d09ade830fa9a3"
COMPONENTS = {
    "action_head": ("action_head--150000_checkpoint.pt", 302242674,
                    "f0135fd1b8f9e3b40c00ee8564c2a76af2fe291a79597885100996b98a70e4bd"),
    "proprio_projector": ("proprio_projector--150000_checkpoint.pt", 67275256,
                          "7ea18c370d8aa1625cc6c10f0d95c4bc101805a8cc843690022fd675e89296c3"),
}


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def convert(directory: Path):
    import torch
    from safetensors.torch import load_file, save_file

    version = tuple(int(x) for x in torch.__version__.split("+")[0].split(".")[:2])
    if version < (2, 6):
        raise RuntimeError("Restricted conversion requires Torch >= 2.6, separate from OFT inference")
    manifest = {"model_repository": REPOSITORY, "model_revision": REVISION,
                "converter_torch": torch.__version__, "loader": "torch.load(weights_only=True,map_location=cpu,mmap=True)",
                "components": {}}
    for name, (filename, expected_size, expected_hash) in COMPONENTS.items():
        source = directory / filename
        if source.stat().st_size != expected_size or sha256(source) != expected_hash:
            raise RuntimeError(f"Published checkpoint checksum mismatch: {filename}")
        state = torch.load(str(source), map_location="cpu", weights_only=True, mmap=True)
        if type(state) not in (dict, OrderedDict) or not 0 < len(state) <= 128:
            raise ValueError(f"Unexpected state dictionary structure: {filename}")
        tensors, total = {}, 0
        for key, value in state.items():
            if type(key) is not str or type(value) is not torch.Tensor:
                raise ValueError("Only plain string-to-Tensor state dictionaries are accepted")
            if value.device.type != "cpu" or value.layout != torch.strided or not value.is_floating_point():
                raise ValueError(f"Unexpected tensor storage/type: {key}")
            total += value.numel() * value.element_size()
            if total > expected_size or value.ndim > 4 or not bool(torch.isfinite(value).all()):
                raise ValueError(f"Unexpected tensor size/rank/value: {key}")
            key = key[7:] if key.startswith("module.") else key
            if key in tensors:
                raise ValueError("DDP prefix removal would collide")
            tensors[key] = value.contiguous()
        target = directory / f"{name}.safetensors"
        temporary = target.with_suffix(".safetensors.tmp")
        save_file(tensors, str(temporary), metadata={"source_sha256": expected_hash, "source_revision": REVISION})
        recovered = load_file(str(temporary), device="cpu")
        if recovered.keys() != tensors.keys() or any(not torch.equal(v, recovered[k]) for k, v in tensors.items()):
            raise RuntimeError("Safetensors round trip changed a tensor")
        temporary.replace(target)
        manifest["components"][name] = {
            "original_file": filename, "original_sha256": expected_hash, "original_size_bytes": expected_size,
            "safetensors_file": target.name, "safetensors_sha256": sha256(target),
            "safetensors_size_bytes": target.stat().st_size, "tensor_count": len(tensors),
            "tensor_bytes": total, "tensor_shapes": {k: list(v.shape) for k, v in tensors.items()},
        }
        print(f"Converted and checked {name}: {len(tensors)} tensors", flush=True)
    (directory / "safe_components.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("checkpoint_dir", type=Path)
    convert(parser.parse_args().checkpoint_dir.resolve())
