"""Fixed local model installations. Never accept executable paths from requests."""
from pathlib import Path
import os
from local_platform.runtime_paths import runtime_python, runtime_source
from local_platform.integration.native_profile import IO_PROFILE

ROOT = Path(__file__).resolve().parents[2]
OFT_TRANSFORMERS_REVISION = "bc339d9ad707454c0c115970db43c260067c61ab"
MODELS = {
    "groot17-libero10": {"name": "NVIDIA GR00T N1.7 · LIBERO-10", "module": "groot17",
        "runtime": "policy-groot17", "source": "groot17-source",
        "official_minimum_vram": True,
        "checkpoint": "groot17-libero10/libero_10",
        "repository": "https://huggingface.co/nvidia/GR00T-N1.7-LIBERO",
        "access_note": "Cosmos-Reason2-2B 需要 Hugging Face 访问授权及本机登录；完成安装后再验证。"},
    "pi05-libero": {"name": "Physical Intelligence π0.5 · LIBERO", "module": "pi05",
        "runtime": "policy-pi05", "source": "openpi-source", "checkpoint": "pi05-libero",
        "repository": "https://github.com/Physical-Intelligence/openpi", "access_note": "使用官方公开 LIBERO 检查点，JAX / Orbax 独立环境。"},
    "oft-libero10": {"name": "OpenVLA-OFT · LIBERO-10", "module": "oft",
        "runtime": "policy-oft", "source": "oft-source", "checkpoint": "oft-libero10",
        "repository": "https://huggingface.co/moojink/openvla-7b-oft-finetuned-libero-10",
        "access_note": "使用官方公开检查点，辅助张量经受限加载转换为 safetensors。"},
}


def frozen_model_root():
    location = os.environ.get("SIM_PLATFORM_FROZEN_MODEL_ROOT")
    if not location:
        return None
    root=Path(location)
    if not root.is_absolute() or root.resolve()!=root or not root.is_dir() or not os.statvfs(root).f_flag & os.ST_RDONLY:
        raise ValueError("Frozen VLA assets require their canonical read-only Pod mount")
    return root


def observation_fixture(project):
    model_root = frozen_model_root()
    directory = model_root/"fixtures" if model_root else Path(project)/".local-data/vla-fixtures"
    return directory/"libero10-task0-init0.npz"


def paths(key):
    definition = MODELS[key]
    model_root = frozen_model_root()
    checkpoints = model_root/"checkpoints" if model_root else ROOT/".models"
    return {"checkpoint_dir": checkpoints / definition["checkpoint"],
            "source_path": runtime_source(ROOT, definition["source"]),
            "python": runtime_python(ROOT, definition["runtime"])}


def owns_model(model):
    """Keep the original single-arm checkpoints separate from other profiles."""
    return (model.get("algorithm") in MODELS and model.get("model_kind") == "vision_language_action"
            and model.get("execution_profile") in (None, IO_PROFILE)
            and model.get("io_profile_id") in (None, IO_PROFILE)
            and model.get("benchmark_id") in (None, "libero"))
