"""Offline OpenVLA-OFT LIBERO-10 adapter using the authors' pinned model code.

Image/state/action preprocessing follows the MIT-licensed upstream evaluator:
https://github.com/moojink/openvla-oft/tree/e4287e94541f459edc4feabc4e181f537cd569a8/experiments/robot
Auxiliary heads are converted once with a restricted loader and are loaded
only as safetensors here. No checkpoint Python code or pickle is executed.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.metadata
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys
from types import ModuleType

from .catalog import OFT_TRANSFORMERS_REVISION as TRANSFORMERS_REVISION
from local_platform.native.environment import allowed_environment

SOURCE_REVISION = "e4287e94541f459edc4feabc4e181f537cd569a8"
MODEL_REPOSITORY = "moojink/openvla-7b-oft-finetuned-libero-10"
MODEL_REVISION = "95220f9a3421a7ff12d4218e73d09ade830fa9a3"
UNNORM_KEY = "libero_10_no_noops"


def _verify_checkout(directory: Path, revision: str):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(directory), *args], text=True, timeout=30, env=allowed_environment()).strip()
    if git("rev-parse", "HEAD") != revision or git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError(f"OFT requires clean pinned source {revision} at {directory}")


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _configure_offline_cache():
    # Keep model cache writes in this project without moving HF login tokens.
    cache = Path(os.environ.setdefault(
        "HUGGINGFACE_HUB_CACHE", str(Path(__file__).resolve().parents[2] / ".cache/huggingface/hub")))
    cache.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"


def _expose_inference_packages(source_path: Path):
    """Load native inference modules without eager dataset/training imports.

    Upstream package initializers import its RLDS dataset materializer and
    distributed training strategies. They are unrelated to the HF model and
    the L1 head. Expose those directories as packages; individual model modules
    still execute verbatim from the clean, revision-checked checkout.
    """
    for name in ("prismatic", "prismatic.models", "prismatic.training", "prismatic.vla"):
        directory = source_path.joinpath(*name.split("."))
        existing = sys.modules.get(name)
        if existing is not None:
            if Path(existing.__file__).resolve().parent != directory:
                raise RuntimeError(f"An unrelated {name} package was already imported")
            continue
        package = ModuleType(name)
        package.__file__ = str(directory / "__init__.py")
        package.__package__ = name
        package.__path__ = [str(directory)]
        package.__spec__ = importlib.machinery.ModuleSpec(name, loader=None, is_package=True)
        package.__spec__.submodule_search_locations = package.__path__
        sys.modules[name] = package


def _axis_angle(quaternion):
    """Upstream quat2axisangle, preserving xyzw convention and input arrays."""
    import numpy as np
    quat = np.asarray(quaternion).copy()
    quat[3] = np.clip(quat[3], -1.0, 1.0)
    denominator = np.sqrt(1.0 - quat[3] * quat[3])
    if math.isclose(denominator, 0.0):
        return np.zeros(3)
    return quat[:3] * 2.0 * math.acos(quat[3]) / denominator


def _prepare_image(raw_image):
    """Exact upstream rotate/JPEG/Lanczos3/90%-area crop sequence on CPU."""
    import numpy as np
    import tensorflow as tf
    from PIL import Image
    if not isinstance(raw_image, np.ndarray) or raw_image.dtype != np.uint8 or raw_image.shape != (256, 256, 3):
        raise ValueError("OFT camera input must be raw uint8 RGB [256,256,3]")
    with tf.device("/CPU:0"):
        rotated = np.ascontiguousarray(raw_image[::-1, ::-1])
        encoded = tf.image.encode_jpeg(rotated)
        decoded = tf.io.decode_image(encoded, expand_animations=False, dtype=tf.uint8)
        resized = tf.image.resize(decoded, (224, 224), method="lanczos3", antialias=True)
        resized = tf.cast(tf.clip_by_value(tf.round(resized), 0, 255), tf.uint8)
        image = tf.image.convert_image_dtype(resized, tf.float32)
        crop_extent = tf.reshape(tf.clip_by_value(tf.sqrt(0.9), 0, 1), shape=(1,))
        offset = (1 - crop_extent) / 2
        boxes = tf.stack([offset, offset, offset + crop_extent, offset + crop_extent], axis=1)
        image = tf.image.crop_and_resize(tf.expand_dims(image, 0), boxes, tf.range(1), (224, 224))[0]
        image = tf.image.convert_image_dtype(tf.clip_by_value(image, 0, 1), tf.uint8, saturate=True)
    return Image.fromarray(image.numpy()).convert("RGB")


def _prepare_state(observation, statistics):
    import numpy as np
    fields = {}
    for name, length in (("robot0_eef_pos", 3), ("robot0_eef_quat", 4), ("robot0_gripper_qpos", 2)):
        value = np.asarray(observation[name])
        if value.shape != (length,) or not np.isfinite(value).all():
            raise ValueError(f"Invalid OFT state field {name}")
        fields[name] = value
    state = np.concatenate((fields["robot0_eef_pos"], _axis_angle(fields["robot0_eef_quat"]), fields["robot0_gripper_qpos"]))
    low, high = np.asarray(statistics["q01"]), np.asarray(statistics["q99"])
    mask = np.asarray(statistics.get("mask", np.ones_like(low, dtype=bool)))
    if low.shape != (8,) or high.shape != (8,) or mask.shape != (8,):
        raise ValueError("OFT checkpoint has invalid 8-dimensional proprio statistics")
    return np.clip(np.where(mask, 2 * (state - low) / (high - low + 1e-8) - 1, state), -1.0, 1.0)


class Adapter:
    prediction_horizon = 8
    execution_horizon = 8

    def __init__(self, checkpoint_dir: Path, source_path: Path, device="cuda:0"):
        checkpoint_dir, source_path = Path(checkpoint_dir).resolve(), Path(source_path).resolve()
        _verify_checkout(source_path, SOURCE_REVISION)
        # All HF loaders below have local_files_only=True; these also prevent
        # ancillary libraries from resolving unrequested remote resources.
        _configure_offline_cache()
        os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
        sys.path.insert(0, str(source_path))
        _expose_inference_packages(source_path)
        import torch
        import transformers
        from safetensors.torch import load_file
        from transformers import AutoTokenizer
        from prismatic.extern.hf.configuration_prismatic import OpenVLAConfig
        from prismatic.extern.hf.modeling_prismatic import OpenVLAForActionPrediction
        from prismatic.extern.hf.processing_prismatic import PrismaticImageProcessor, PrismaticProcessor
        from prismatic.models.action_heads import L1RegressionActionHead
        from prismatic.models.projectors import ProprioProjector
        from prismatic.vla.constants import ACTION_DIM, NUM_ACTIONS_CHUNK, PROPRIO_DIM
        import prismatic
        if Path(prismatic.__file__).resolve().parent != source_path / "prismatic":
            raise RuntimeError("Imported prismatic differs from the pinned OFT checkout")
        if transformers.__version__ != "4.40.1":
            raise RuntimeError("OFT requires its authors' Transformers 4.40.1 fork")
        transformer_source = Path(transformers.__file__).resolve().parents[2]
        _verify_checkout(transformer_source, TRANSFORMERS_REVISION)
        if (NUM_ACTIONS_CHUNK, ACTION_DIM, PROPRIO_DIM) != (8, 7, 8):
            raise RuntimeError("OFT source selected non-LIBERO constants")
        if str(torch.__version__).split("+")[0] != "2.2.0":
            raise RuntimeError("Pinned OFT reference runtime requires Torch 2.2.0")
        self.device = torch.device(device)
        if self.device.type != "cuda" or not torch.cuda.is_available():
            raise RuntimeError("OFT policy inference requires a CUDA GPU")
        self.dtype = torch.bfloat16
        self.checkpoint_dir = checkpoint_dir
        component_manifest = json.loads((checkpoint_dir / "safe_components.json").read_text())
        if component_manifest.get("model_revision") != MODEL_REVISION:
            raise RuntimeError("OFT component manifest revision differs from the pinned checkpoint")
        component_paths = {}
        for component in ("action_head", "proprio_projector"):
            entry = component_manifest["components"][component]
            path = checkpoint_dir / f"{component}.safetensors"
            if _sha256(path) != entry["safetensors_sha256"]:
                raise RuntimeError(f"OFT safe component checksum mismatch: {component}")
            component_paths[component] = path
        config = OpenVLAConfig.from_pretrained(str(checkpoint_dir), local_files_only=True)
        # Direct pinned classes replace upstream's auto-map mutation and
        # trust_remote_code=True. Loading only merged safetensors needs no pickle.
        self.model = OpenVLAForActionPrediction.from_pretrained(
            str(checkpoint_dir), config=config, torch_dtype=self.dtype,
            low_cpu_mem_usage=True, use_safetensors=True, local_files_only=True,
        ).eval().to(self.device)
        self.model.vision_backbone.set_num_images_in_input(2)
        self.model.norm_stats = json.loads((checkpoint_dir / "dataset_statistics.json").read_text())
        if UNNORM_KEY not in self.model.norm_stats:
            raise RuntimeError(f"OFT checkpoint has no {UNNORM_KEY} normalization statistics")
        image_processor = PrismaticImageProcessor.from_pretrained(str(checkpoint_dir), local_files_only=True)
        tokenizer = AutoTokenizer.from_pretrained(str(checkpoint_dir), local_files_only=True, trust_remote_code=False)
        self.processor = PrismaticProcessor(image_processor=image_processor, tokenizer=tokenizer)
        dimension = self.model.llm_dim
        self.action_head = L1RegressionActionHead(input_dim=dimension, hidden_dim=dimension, action_dim=7).to(self.dtype).to(self.device)
        self.proprio_projector = ProprioProjector(llm_dim=dimension, proprio_dim=8).to(self.dtype).to(self.device)
        self.action_head.load_state_dict(load_file(str(component_paths["action_head"]), device="cpu"), strict=True)
        self.proprio_projector.load_state_dict(load_file(str(component_paths["proprio_projector"]), device="cpu"), strict=True)
        self.action_head.eval()
        self.proprio_projector.eval()
        self.metadata = {
            "algorithm": "oft-libero10", "model_kind": "vision_language_action",
            "family": "openvla-oft", "model_repository": MODEL_REPOSITORY, "model_revision": MODEL_REVISION,
            "source_revision": SOURCE_REVISION, "transformers_source_revision": TRANSFORMERS_REVISION,
            "checkpoint_dir": str(checkpoint_dir), "source_path": str(source_path), "device": str(self.device),
            "precision": "bfloat16", "quantization": None,
            "attention_implementation": self.model.language_model.config._attn_implementation,
            "source_loading": "native inference modules; dataset/training package initializers omitted",
            "prediction_horizon": 8, "execution_horizon": 8, "unnorm_key": UNNORM_KEY,
            "proprio": "eef_pos3 + quat_xyzw_to_axisangle3 + gripper_qpos2; BOUNDS_Q99 with mask",
            "image_preprocessing": "raw256 RGB -> rotate180 -> TensorFlow JPEG roundtrip -> Lanczos3 224 -> 90% area center crop -> official Prismatic processor",
            "camera_order": ["agentview_image", "robot0_eye_in_hand_image"],
            "action_postprocessing": "native Q99 unnormalization; gripper=-sign(2*g-1), once; clip environment command to [-1,1]",
            "safe_component_conversion": component_manifest,
            "versions": {n: importlib.metadata.version(n) for n in ("torch", "torchvision", "transformers", "tokenizers", "timm", "tensorflow-cpu", "numpy", "safetensors")},
            "reference_warmup": {"steps": 10, "action": [0, 0, 0, 0, 0, 0, -1]},
            "reference_task_horizon": 520,
        }

    def reset(self, seed: int):
        import numpy as np
        import torch
        random.seed(seed)
        np.random.seed(seed)
        torch.manual_seed(seed)
        torch.cuda.manual_seed_all(seed)
        self.metadata["episode_seed"] = int(seed)

    def reset_episode(self):
        """OFT keeps no episode history; task RNGs continue across episodes."""
        pass

    def predict_chunk(self, observation: dict, instruction: str):
        import numpy as np
        import torch
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("OFT requires a nonempty task instruction")
        images = [_prepare_image(observation[key]) for key in ("agentview_image", "robot0_eye_in_hand_image")]
        state = _prepare_state(observation, self.model.norm_stats[UNNORM_KEY]["proprio"])
        prompt = f"In: What action should the robot take to {instruction.lower()}?\nOut:"
        with torch.inference_mode():
            inputs = self.processor(prompt, images[0]).to(self.device, dtype=self.dtype)
            wrist = self.processor(prompt, images[1]).to(self.device, dtype=self.dtype)
            inputs["pixel_values"] = torch.cat([inputs["pixel_values"], wrist["pixel_values"]], dim=1)
            actions, _ = self.model.predict_action(
                **inputs, unnorm_key=UNNORM_KEY, do_sample=False, proprio=state,
                proprio_projector=self.proprio_projector, action_head=self.action_head,
                noisy_action_projector=None, use_film=False,
            )
        actions = np.asarray(actions).copy()
        if actions.shape != (8, 7) or not np.isfinite(actions).all():
            raise RuntimeError("OFT returned an invalid/nonfinite action chunk")
        actions[:, -1] = -np.sign(2 * actions[:, -1] - 1)
        self.metadata["last_prediction_clipped_values"] = int(np.count_nonzero(np.abs(actions) > 1.0))
        return np.ascontiguousarray(np.clip(actions, -1.0, 1.0), dtype=np.float32)
