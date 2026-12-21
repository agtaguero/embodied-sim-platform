"""Validate the installed OFT adapter using only scratch space and the candidate's own sources."""

import json
import os
from pathlib import Path
import sys
import tempfile


def main():
    root = Path.cwd()
    if ((os.getuid(), os.getgid()) != (1000, 1000) or os.access(root, os.W_OK)
            or Path(sys.prefix) != root / ".runtimes/envs/policy-oft" or sys.version_info[:2] != (3, 10)):
        raise ValueError("OFT requires the staged worker interpreter under the image account")
    runtime, = json.loads(Path("/opt/native-build/inventory.json").read_bytes())["runtimes"]
    spec = json.loads((root / "config/runtime-specs/policy-oft/candidate-image-build.json").read_bytes())
    expected, = spec["runtimes"]
    if (runtime["name"] != "policy-oft" or any(runtime[key] != expected[key] for key in
                                              ("name", "lock_sha256", "editable_source", "resolve_after_editables"))):
        raise ValueError("The installed OFT environment differs from the pinned recipe")
    sys.path.insert(0, str(root))
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    from local_platform.vla import oft

    oft._configure_offline_cache()
    with tempfile.TemporaryFile(dir=os.environ["HUGGINGFACE_HUB_CACHE"]):
        pass
    source = root / ".runtimes/sources/oft-source"
    oft._verify_checkout(source, oft.SOURCE_REVISION)
    sys.path.insert(0, str(source))
    oft._expose_inference_packages(source)
    import torch
    import transformers
    from local_platform.rpc import policy_pb2_grpc
    from prismatic.extern.hf.modeling_prismatic import OpenVLAForActionPrediction
    from prismatic.extern.hf.processing_prismatic import PrismaticProcessor
    from prismatic.models.action_heads import L1RegressionActionHead
    from prismatic.models.projectors import ProprioProjector

    fork = root / ".runtimes/sources/oft-transformers-source"
    oft._verify_checkout(fork, oft.TRANSFORMERS_REVISION)
    if (Path(transformers.__file__).resolve() != fork / "src/transformers/__init__.py"
            or transformers.__version__ != "4.40.1" or torch.cuda.is_initialized()):
        raise ValueError("Unexpected OFT provider, version or device initialization")
    classes = (OpenVLAForActionPrediction, PrismaticProcessor, L1RegressionActionHead, ProprioProjector)
    if not policy_pb2_grpc.__file__ or not all(
        Path(sys.modules[cls.__module__].__file__).resolve().is_relative_to(source / "prismatic") for cls in classes
    ):
        raise ValueError("Expected the image RPC bindings and the selected OFT checkout")
    print("Verified OFT worker, Transformers 4.40.1, Prismatic and RPC imports without CUDA initialization")


if __name__ == "__main__":
    main()
