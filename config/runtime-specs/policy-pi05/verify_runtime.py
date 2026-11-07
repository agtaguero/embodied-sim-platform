"""Check the frozen runtime on CPU without loading weights or claiming inference."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / ".sim-platform-root").is_file())
    specification = json.loads((Path(__file__).with_name("source.json")).read_text())
    source = root / ".runtimes/sources/openpi-source"
    revision = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if revision != specification["revision"]:
        raise RuntimeError("OpenPI source revision does not match the frozen specification")
    for relative, expected in specification["files_sha256"].items():
        if hashlib.sha256((source / relative).read_bytes()).hexdigest() != expected:
            raise RuntimeError(f"OpenPI source differs from the frozen release: {relative}")
    expected_versions = {
        **specification["core_dependencies"], "jaxlib": "0.5.3",
        "grpcio": "1.73.0", "protobuf": "4.25.8",
    }
    actual = {name: importlib.metadata.version(name) for name in expected_versions}
    if actual != expected_versions:
        raise RuntimeError(f"Runtime package versions do not match: {actual}")
    # This test is deliberately CPU-only; platform admission separately performs
    # a real CUDA forward using the complete, hash-verified checkpoint.
    os.environ["JAX_PLATFORMS"] = "cpu"
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    sys.path[:0] = [str(root), str(source / "src"),
                   str(source / "packages/openpi-client/src")]
    import jax
    from openpi.policies import policy_config
    from openpi.training import config
    from local_platform.rpc import policy_pb2, policy_pb2_grpc

    model = config.get_config("pi05_libero")
    if model.model.action_horizon != 10 or not model.model.pi05:
        raise RuntimeError("The frozen official pi05_libero configuration changed")
    if any(device.platform != "cpu" for device in jax.devices()):
        raise RuntimeError("The installation import check must not allocate CUDA")
    assert callable(policy_config.create_trained_policy)
    assert policy_pb2.DESCRIPTOR and policy_pb2_grpc
    print(json.dumps({"status": "runtime_imports_verified", "source_revision": revision,
                      "versions": actual, "action_horizon": model.model.action_horizon,
                      "devices": [str(device) for device in jax.devices()],
                      "weights_loaded": False, "model_inference_validated": False}, sort_keys=True))


if __name__ == "__main__":
    main()
