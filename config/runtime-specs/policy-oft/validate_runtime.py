"""CPU-only import, processor and safe-head structure checks before GPU validation."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ.update(CUDA_VISIBLE_DEVICES="", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    source, checkpoint = args.source.resolve(), args.checkpoint.resolve()
    sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / ".sim-platform-root").is_file())))
    from local_platform.vla.oft import SOURCE_REVISION, TRANSFORMERS_REVISION, _configure_offline_cache, _expose_inference_packages, _verify_checkout
    _configure_offline_cache()
    _verify_checkout(source, SOURCE_REVISION)
    _expose_inference_packages(source)
    import numpy as np
    import torch
    import transformers
    from PIL import Image
    from safetensors.torch import load_file
    from prismatic.extern.hf.configuration_prismatic import OpenVLAConfig
    from prismatic.extern.hf.modeling_prismatic import OpenVLAForActionPrediction
    from prismatic.extern.hf.processing_prismatic import PrismaticImageProcessor, PrismaticProcessor
    from prismatic.models.action_heads import L1RegressionActionHead
    from prismatic.models.projectors import ProprioProjector
    from transformers import AutoTokenizer
    _verify_checkout(Path(transformers.__file__).resolve().parents[2], TRANSFORMERS_REVISION)
    config = OpenVLAConfig.from_pretrained(checkpoint, local_files_only=True)
    processor = PrismaticProcessor(
        image_processor=PrismaticImageProcessor.from_pretrained(checkpoint, local_files_only=True),
        tokenizer=AutoTokenizer.from_pretrained(checkpoint, local_files_only=True, trust_remote_code=False),
    )
    inputs = processor("In: What action should the robot take to test?\nOut:", Image.fromarray(np.zeros((224, 224, 3), np.uint8)))
    dimension = config.text_config.hidden_size
    with torch.device("meta"):
        components = {
            "action_head": L1RegressionActionHead(input_dim=dimension, hidden_dim=dimension, action_dim=7),
            "proprio_projector": ProprioProjector(llm_dim=dimension, proprio_dim=8),
        }
    shapes = {}
    for name, module in components.items():
        expected = module.state_dict()
        actual = load_file(str(checkpoint / f"{name}.safetensors"), device="cpu")
        assert set(expected) == set(actual), f"Native {name} keys mismatch"
        for key in expected:
            assert expected[key].shape == actual[key].shape, f"Native {name}.{key} shape mismatch"
            assert torch.isfinite(actual[key]).all(), f"Nonfinite {name}.{key}"
        shapes[name] = {key: list(value.shape) for key, value in actual.items()}
    report = {
        "validation_kind": "cpu_runtime_and_structure_check",
        "source_revision": SOURCE_REVISION, "transformers_source_revision": TRANSFORMERS_REVISION,
        "model_class": OpenVLAForActionPrediction.__name__,
        "versions": {name: importlib.metadata.version(name) for name in (
            "torch", "torchvision", "transformers", "tokenizers", "timm", "numpy", "tensorflow-cpu", "safetensors", "grpcio", "protobuf")},
        "processor_shapes": {key: list(value.shape) for key, value in inputs.items()},
        "safe_component_shapes": shapes, "gpu_inference_tested": False,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({key: value for key, value in report.items() if key != "safe_component_shapes"}, indent=2))


if __name__ == "__main__":
    main()
