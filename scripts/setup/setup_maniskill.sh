#!/usr/bin/env bash
# All packages and assets belong to this project, never another conda environment.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
runtime_dir="$(sim_platform_env_dir "$project_dir" "maniskill")"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-120}"
torch_variant=""
asset_selection=""
assets_only=0
ppo_evaluation=0
while (($#)); do
  case "$1" in
    --cuda) torch_variant=cu128; shift ;;
    --cpu) torch_variant=cpu; shift ;;
    --assets)
      [[ $# -ge 2 ]] || { echo '--assets needs a native task ID or all' >&2; exit 2; }
      asset_selection="$2"; shift 2 ;;
    --assets-only) assets_only=1; shift ;;
    --ppo-evaluation) ppo_evaluation=1; shift ;;
    -h|--help)
      echo 'Usage: scripts/setup/setup_maniskill.sh [--cpu|--cuda] [--assets TASK_ID|all] [--assets-only] [--ppo-evaluation]'
      echo 'Installs ManiSkill 3.0.1 with CUDA by default. --cpu keeps a CPU-only environment.'
      echo 'Assets are only downloaded when requested; demonstrations are never downloaded.'
      echo '--ppo-evaluation adds pinned dependencies for the original PPO evaluation entry.'
      exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
if [[ -z "$torch_variant" && -x "$runtime_dir/bin/python" ]]; then
  torch_variant="$("$runtime_dir/bin/python" - <<'PYTORCH'
from importlib.metadata import PackageNotFoundError, version
try:
    installed = version('torch')
except PackageNotFoundError:
    installed = ''
print('cpu' if installed.endswith('+cpu') else 'cu128')
PYTORCH
)"
fi
torch_variant="${torch_variant:-cu128}"
if [[ "$assets_only" -eq 0 ]]; then
  sim_platform_require_uv "$uv_bin"
  python3 -B "$project_dir/scripts/setup/native_materials.py" maniskill-host
  [[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python 3.12 "$runtime_dir"
  # The existing lock contains CPU torch; filter that one line so CUDA is not
  # silently replaced while installing the remaining pinned packages.
  requirements_tmp="$(mktemp "$project_dir/.maniskill-requirements.XXXXXX")"
  trap 'rm -f "$requirements_tmp"' EXIT
  sed '/^torch==/d' "$project_dir/config/runtime-specs/maniskill/requirements.txt" > "$requirements_tmp"
  if [[ "$torch_variant" == cu128 ]]; then
    # Reuse an existing project wheelhouse when available. This installs into
    # ManiSkill's own venv and does not alter or import a model runtime.
    cached_wheels="$project_dir/.cache/wheels/groot17"
    if [[ -f "$cached_wheels/torch-2.9.0+cu128-cp312-cp312-manylinux_2_28_x86_64.whl" ]]; then
      if ! "$uv_bin" pip install --python "$runtime_dir/bin/python" --offline --find-links "$cached_wheels" 'torch==2.9.0+cu128'; then
        "$uv_bin" pip install --python "$runtime_dir/bin/python" --find-links "$cached_wheels" 'torch==2.9.0+cu128'
      fi
    else
      # Only the CUDA build of torch needs the PyTorch release index. The NVIDIA
      # dependencies are published on PyPI and can reuse the normal uv cache.
      "$uv_bin" pip install --python "$runtime_dir/bin/python" --index-url https://pypi.org/simple \
        --find-links https://download.pytorch.org/whl/cu128/torch/ 'torch==2.9.0+cu128'
    fi
  else
    "$uv_bin" pip install --python "$runtime_dir/bin/python" --index-url https://download.pytorch.org/whl/cpu 'torch==2.7.1+cpu'
  fi
  "$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$requirements_tmp" 'svgpathtools==1.6.1'
fi
[[ -x "$runtime_dir/bin/python" ]] || { echo 'Install the private ManiSkill runtime first.' >&2; exit 1; }
if [[ "$ppo_evaluation" -eq 1 ]]; then
  sim_platform_require_uv "$uv_bin"
  # Resolution is read-only; only an explicit cache miss permits network access.
  # Copy package files so this environment never shares mutable installed files.
  export UV_LINK_MODE=copy
  install_command=("$uv_bin" pip install --python "$runtime_dir/bin/python"
    -r "$project_dir/config/runtime-specs/maniskill/ppo-evaluation-requirements.txt")
  offline_status=0
  "$project_dir/.venv/bin/python" "$project_dir/scripts/setup/runtime_installation.py" \
    --install-from-cache "${install_command[@]}" || offline_status=$?
  if [[ "$offline_status" -eq 3 ]]; then
    "${install_command[@]}"
  elif [[ "$offline_status" -ne 0 ]]; then
    exit "$offline_status"
  fi
fi
export MS_ASSET_DIR="$project_dir/.runtimes/assets/maniskill"
export MPLCONFIGDIR="$project_dir/.cache/matplotlib"
export PYTHONPATH="$project_dir${PYTHONPATH:+:$PYTHONPATH}"
if [[ "$torch_variant" == cu128 && "$assets_only" -eq 0 ]]; then
  "$runtime_dir/bin/python" -m local_platform.runners.maniskill --gpu-libraries
fi
if [[ -n "$asset_selection" ]]; then
  "$runtime_dir/bin/python" -m scripts.setup.maniskill_archives "$asset_selection"
fi
"$runtime_dir/bin/python" -c 'from local_platform.runners.maniskill import runtime_status; import json,sys; s=runtime_status(sys.executable); print(json.dumps(s,ensure_ascii=False,indent=2)); sys.exit(0 if s["available"] else 1)'
