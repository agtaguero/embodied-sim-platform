"""NVIDIA GR00T N1.7 LIBERO-10 policy adapter.

The environment stays in its own process. Only this policy process imports the
official GR00T implementation and reads model weights. Image/state/gripper
mapping follows NVIDIA's gr00t/eval/sim/LIBERO/libero_env.py at SOURCE_REVISION.
The checkpoint's native processor owns cropping, normalization and decoding.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import importlib.metadata
import math
import os
from pathlib import Path
import random
import subprocess
import sys

import numpy as np
from local_platform.native.environment import allowed_environment


SOURCE_REVISION = "dac54b313160c201c450f97df0fd74ebd379c892"
MODEL_REPOSITORY = "nvidia/GR00T-N1.7-LIBERO"
MODEL_REVISION = "94a57dda8a41d792233ef415459864719d10691d"
COSMOS_REPOSITORY = "nvidia/Cosmos-Reason2-2B"
COSMOS_REVISION = "9ce19a195e423419c349abfc86fd07178b230561"
STATE_KEYS = ("x", "y", "z", "roll", "pitch", "yaw", "gripper")
RUNTIME_VERSIONS = {
    "torch": "2.9.0+cu128", "torchvision": "0.24.0+cu128", "transformers": "4.57.3",
    "diffusers": "0.35.1", "flash-attn": "2.8.3", "numpy": "1.26.4",
    "albumentations": "1.4.18", "opencv-python-headless": "4.11.0.86",
}


@contextmanager
def _local_cosmos_processor(processing, snapshot: Path):
    """Resolve the fixed backbone's processor locally during policy construction.

    Transformers 4.57.3 probes Hub model tags for remote tokenizer names even
    in offline mode. A local path keeps its native tokenizer implementation and
    all checkpoint settings while avoiding that metadata request.
    """
    original = processing.build_processor

    def local_processor(model_name, loading_kwargs):
        if model_name != COSMOS_REPOSITORY:
            raise ValueError("GR00T requested an unregistered processor backbone")
        return original(str(snapshot), {**loading_kwargs, "local_files_only": True})

    processing.build_processor = local_processor
    try:
        yield
    finally:
        processing.build_processor = original


def _array(observation: dict, key: str, shape: tuple, dtype: np.dtype) -> np.ndarray:
    value = observation.get(key)
    if not isinstance(value, np.ndarray) or value.shape != shape or value.dtype != dtype:
        raise ValueError(f"{key} must be a {np.dtype(dtype).name} array of shape {shape}")
    if not np.isfinite(value).all():
        raise ValueError(f"{key} contains non-finite values")
    return value


def _axisangle(quaternion: np.ndarray) -> np.ndarray:
    """Official LIBERO xyzw quaternion conversion, without mutating the input."""
    quat = quaternion.copy()
    quat[3] = np.clip(quat[3], -1.0, 1.0)
    den = np.sqrt(1.0 - quat[3] * quat[3])
    if math.isclose(float(den), 0.0):
        return np.zeros(3, dtype=np.float32)
    return np.asarray((quat[:3] * 2.0 * math.acos(float(quat[3]))) / den, dtype=np.float32)


def prepare_observation(observation: dict[str, np.ndarray], instruction: str,
                        language_key: str) -> dict:
    """Map raw native observations to the official strict batched Policy API."""
    if not isinstance(instruction, str) or not instruction.strip():
        raise ValueError("A non-empty LIBERO task instruction is required")
    image = _array(observation, "agentview_image", (256, 256, 3), np.uint8)
    wrist = _array(observation, "robot0_eye_in_hand_image", (256, 256, 3), np.uint8)
    xyz = _array(observation, "robot0_eef_pos", (3,), np.float32)
    quat = _array(observation, "robot0_eef_quat", (4,), np.float32)
    gripper = _array(observation, "robot0_gripper_qpos", (2,), np.float32)
    # NVIDIA calls these fields roll/pitch/yaw but supplies axis-angle components.
    pose = np.concatenate((xyz, _axisangle(quat))).astype(np.float32, copy=False)
    state = {key: pose[i:i + 1].reshape(1, 1, 1) for i, key in enumerate(STATE_KEYS[:6])}
    state["gripper"] = gripper.copy().reshape(1, 1, 2)
    return {
        "video": {
            "image": np.ascontiguousarray(image[::-1, ::-1])[None, None],
            "wrist_image": np.ascontiguousarray(wrist[::-1, ::-1])[None, None],
        },
        "state": state,
        "language": {language_key: [[instruction]]},
    }


def decode_environment_actions(actions: dict[str, np.ndarray], horizon: int) -> np.ndarray:
    """Join decoded GR00T streams and apply official LIBERO gripper convention."""
    streams = []
    for key in STATE_KEYS:
        value = np.asarray(actions[key])
        if value.shape != (1, horizon, 1) or not np.isfinite(value).all():
            raise ValueError(f"GR00T action.{key} must be finite with shape (1, {horizon}, 1)")
        streams.append(value)
    chunk = np.concatenate(streams, axis=-1)[0].astype(np.float32, copy=True)
    # Official: [0,1] -> [-1,1], binarize, then invert (native -1 open/+1 close).
    chunk[:, -1] = -np.sign(2.0 * chunk[:, -1] - 1.0)
    # Native OSC controllers clip normalized commands to these bounds too.
    return np.ascontiguousarray(np.clip(chunk, -1.0, 1.0), dtype=np.float32)


class Adapter:
    def __init__(self, checkpoint_dir: Path, source_path: Path, device: str = "cuda:0"):
        self.checkpoint_dir = Path(checkpoint_dir).resolve(strict=True)
        source_path = Path(source_path).resolve(strict=True)
        revision = subprocess.check_output(
            ["git", "-C", str(source_path), "rev-parse", "HEAD"], text=True
        , env=allowed_environment()).strip()
        if revision != SOURCE_REVISION:
            raise ValueError(f"GR00T source revision must be {SOURCE_REVISION}; got {revision}")
        cache = self.checkpoint_dir / "dependencies/huggingface"
        model_cache = cache / "models--nvidia--Cosmos-Reason2-2B"
        snapshot = model_cache / "snapshots" / COSMOS_REVISION
        required = ("config.json", "model.safetensors", "preprocessor_config.json", "tokenizer.json",
                    "tokenizer_config.json", "chat_template.json", "video_preprocessor_config.json",
                    "merges.txt", "vocab.json", "generation_config.json")
        ref = model_cache / "refs/main"
        if (not ref.is_file() or ref.read_text().strip() != COSMOS_REVISION
                or any(not (snapshot / name).is_file() for name in required)):
            raise RuntimeError("Authorized Cosmos-Reason2-2B offline assets are missing; obtain access, log in locally, and run setup_groot17.sh --cosmos")
        versions = {name: importlib.metadata.version(name) for name in RUNTIME_VERSIONS}
        if versions != RUNTIME_VERSIONS:
            raise RuntimeError("GR00T inference packages differ from the fixed runtime; rerun setup_groot17.sh --environment-only")
        # Set before importing Hugging Face; preserve the user's login location.
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["HUGGINGFACE_HUB_CACHE"] = str(cache)
        os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")
        os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
        sys.path.insert(0, str(source_path))
        import torch
        if torch.version.cuda != "12.8":
            raise RuntimeError("GR00T requires the fixed official CUDA 12.8 build")
        import gr00t
        if not Path(gr00t.__file__).resolve().is_relative_to(source_path):
            raise RuntimeError("GR00T was imported from a different source checkout")
        from gr00t.policy import Gr00tPolicy
        from gr00t.data.embodiment_tags import EmbodimentTag
        from gr00t.model.gr00t_n1d7 import processing_gr00t_n1d7

        if not str(device).startswith("cuda") or not torch.cuda.is_available():
            raise RuntimeError("GR00T N1.7 requires the configured CUDA GPU; no CPU fallback")
        if not torch.cuda.is_bf16_supported():
            raise RuntimeError("GR00T N1.7 requires BF16 support")
        self._torch = torch
        with _local_cosmos_processor(processing_gr00t_n1d7, snapshot):
            self._policy = Gr00tPolicy(
                model_path=str(self.checkpoint_dir), embodiment_tag=EmbodimentTag.LIBERO_PANDA,
                device=device, strict=True,
            )
        modalities = self._policy.get_modality_config()
        if tuple(modalities["action"].modality_keys) != STATE_KEYS:
            raise ValueError("Checkpoint action layout does not match LIBERO Panda")
        for name in ("video", "state", "language"):
            if modalities[name].delta_indices != [0]:
                raise ValueError(f"Unexpected GR00T LIBERO {name} history")
        self.prediction_horizon = len(modalities["action"].delta_indices)
        self.execution_horizon = 8
        if self.prediction_horizon < self.execution_horizon:
            raise ValueError("Checkpoint action horizon is shorter than official execution horizon")
        config = json.loads((self.checkpoint_dir / "config.json").read_text())
        self.metadata = {
            "algorithm": "groot17-libero10", "model_kind": "vision_language_action",
            "repository": MODEL_REPOSITORY, "revision": MODEL_REVISION,
            "source_revision": SOURCE_REVISION, "embodiment": "LIBERO_PANDA",
            "backbone_repository": COSMOS_REPOSITORY, "backbone_revision": COSMOS_REVISION,
            "processor_loading": "native processor from verified local Cosmos snapshot; local_files_only",
            "compute_dtype": "bfloat16", "device": device,
            "runtime_versions": versions, "cuda_build_version": torch.version.cuda,
            "prediction_horizon": self.prediction_horizon,
            "execution_horizon": self.execution_horizon,
            "model_internal_action_horizon": config.get("action_horizon"),
            "preprocessing": {
                "cameras": ["agentview_image", "robot0_eye_in_hand_image"],
                "raw_image_shape": [256, 256, 3], "rotation_degrees": 180,
                "image_crop_and_resize": "official checkpoint Gr00tN1d7Processor.eval",
                "state": "eef_xyz + quaternion_xyzw_to_axisangle + gripper_qpos[2]",
                "normalization": "official checkpoint statistics.json and processor_config.json",
                "gripper": "-sign(2 * decoded_gripper - 1), exactly once",
                "output_bounds": [-1.0, 1.0],
            },
            "reference": f"https://github.com/NVIDIA/Isaac-GR00T/blob/{SOURCE_REVISION}/gr00t/eval/sim/LIBERO/libero_env.py",
            "evaluation_note": "Platform common-case protocol; not NVIDIA's published 720-step result",
            "network_during_inference": False,
        }

    def reset(self, seed: int) -> None:
        if not isinstance(seed, int) or seed < 0 or seed >= 2**32:
            raise ValueError("seed must be an integer in [0, 2**32)")
        random.seed(seed)
        np.random.seed(seed)
        self._torch.manual_seed(seed)
        self._torch.cuda.manual_seed_all(seed)
        self._policy.reset()

    def reset_episode(self) -> None:
        """Clear GR00T history without reseeding Python, NumPy or Torch."""
        self._policy.reset()

    def predict_chunk(self, observation: dict[str, np.ndarray], instruction: str) -> np.ndarray:
        payload = prepare_observation(observation, instruction, self._policy.language_key)
        with self._torch.inference_mode():
            actions, _ = self._policy.get_action(payload)
        return decode_environment_actions(actions, self.prediction_horizon)
