"""Fixed local model installations. Never accept executable paths from requests."""
from pathlib import Path
from local_platform.runtime_paths import runtime_python, runtime_source

ROOT = Path(__file__).resolve().parents[2]
MODELS = {
    "groot17-libero10": {"name": "NVIDIA GR00T N1.7 · LIBERO-10", "module": "groot17",
        "runtime": "policy-groot17", "source": "groot17-source",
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


def paths(key):
    definition = MODELS[key]
    return {"checkpoint_dir": ROOT / ".models" / definition["checkpoint"],
            "source_path": runtime_source(ROOT, definition["source"]),
            "python": runtime_python(ROOT, definition["runtime"])}
