"""Child process environments: an allowlist of this process's variables.

Also the offline model environment, preserving the allocated device scope.
"""
import os
from pathlib import Path
import re
ROOT = Path(__file__).resolve().parents[2]


# Child processes inherit only what a runtime needs to locate tools, devices,
# locales, caches and network proxies. Credentials stay in the control plane:
# a credential-like name is dropped even under an allowed prefix. Callers pass
# any further setting explicitly as an override.
INHERITED = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TMP", "TEMP",
    "LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE", "PYTHONNOUSERSITE",
    "VIRTUAL_ENV", "CONDA_PREFIX", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
    "MUJOCO_GL", "MUJOCO_EGL_DEVICE_ID", "PYOPENGL_PLATFORM", "EGL_PLATFORM", "LIBGL_ALWAYS_SOFTWARE",
    "GALLIUM_DRIVER", "VK_ICD_FILENAMES", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    "HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "HF_DATASETS_CACHE", "HF_HUB_OFFLINE", "HF_DATASETS_OFFLINE",
    "TRANSFORMERS_OFFLINE", "TRANSFORMERS_CACHE", "TORCH_HOME", "MPLCONFIGDIR", "NUMBA_CACHE_DIR",
    "TRITON_CACHE_DIR", "MS_ASSET_DIR", "LIBERO_CONFIG_PATH", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
    "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS", "LP_NUM_THREADS", "XLA_PYTHON_CLIENT_PREALLOCATE",
    "XLA_PYTHON_CLIENT_MEM_FRACTION", "JAX_PLATFORMS",
})
INHERITED_PREFIXES = ("LC_", "SIM_PLATFORM_", "XDG_", "CUDA_", "NVIDIA_", "MESA_", "__EGL_", "__GLX_", "NCCL_")
CREDENTIAL = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE|API_?KEY|ACCESS_?KEY|AUTH|COOKIE", re.IGNORECASE)


def inherited(name):
    return (name in INHERITED or name.startswith(INHERITED_PREFIXES)) and CREDENTIAL.search(name) is None


def allowed_environment(base=None, **overrides):
    """The allowlisted part of ``base`` (default: this process), plus explicit overrides."""
    source = os.environ if base is None else base
    result = {name: value for name, value in source.items() if inherited(name)}
    result.update(overrides)
    return result

def process_environment(config):
    """Use the same explicit GPU for qualification, probing and execution."""
    environment = allowed_environment(PYTHONPATH=str(ROOT), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                                      XLA_PYTHON_CLIENT_PREALLOCATE="false", PYTHONDONTWRITEBYTECODE="1")
    if "cuda_device" in config:
        raise ValueError("Select GPU devices in execution capacity, not in model bindings")
    return environment
