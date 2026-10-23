#!/usr/bin/env bash
# All packages and assets belong to this project, never another conda environment.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
runtime_dir="$project_dir/.runtimes/maniskill"
uv_bin="${UV_BIN:-$HOME/.local/bin/uv}"
export UV_CACHE_DIR="$project_dir/.cache/uv"
export UV_PYTHON_INSTALL_DIR="$project_dir/.cache/uv-python"
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-120}"
torch_variant=cpu
asset_selection=""
assets_only=0
while (($#)); do
  case "$1" in
    --cuda) torch_variant=cu128; shift ;;
    --cpu) torch_variant=cpu; shift ;;
    --assets)
      [[ $# -ge 2 ]] || { echo '--assets needs a native task ID or all' >&2; exit 2; }
      asset_selection="$2"; shift 2 ;;
    --assets-only) assets_only=1; shift ;;
    -h|--help)
      echo 'Usage: scripts/setup/setup_maniskill.sh [--cpu|--cuda] [--assets TASK_ID|all] [--assets-only]'
      echo 'Installs ManiSkill 3.0.1. --cuda enables native GPU physics/visual observations.'
      echo 'Assets are only downloaded when requested; demonstrations are never downloaded.'
      exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
if [[ "$assets_only" -eq 0 ]]; then
  [[ -x "$uv_bin" ]] || { echo 'uv is required; set UV_BIN to its executable path.' >&2; exit 1; }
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
      "$uv_bin" pip install --python "$runtime_dir/bin/python" --index-url https://download.pytorch.org/whl/cu128 'torch==2.9.0+cu128'
    fi
  else
    "$uv_bin" pip install --python "$runtime_dir/bin/python" --index-url https://download.pytorch.org/whl/cpu 'torch==2.7.1+cpu'
  fi
  "$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$requirements_tmp" 'svgpathtools==1.6.1'
fi
[[ -x "$runtime_dir/bin/python" ]] || { echo 'Install the private ManiSkill runtime first.' >&2; exit 1; }
export MS_ASSET_DIR="$project_dir/.runtimes/assets/maniskill"
export MPLCONFIGDIR="$project_dir/.cache/matplotlib"
export PYTHONPATH="$project_dir${PYTHONPATH:+:$PYTHONPATH}"
if [[ "$torch_variant" == cu128 && "$assets_only" -eq 0 ]]; then
  "$runtime_dir/bin/python" -m local_platform.runners.maniskill --gpu-libraries
fi
if [[ -n "$asset_selection" ]]; then
  "$runtime_dir/bin/python" -m local_platform.runners.maniskill --assets "$asset_selection"
fi
"$runtime_dir/bin/python" -c 'from local_platform.runners.maniskill import runtime_status; import json,sys; s=runtime_status(sys.executable); print(json.dumps(s,ensure_ascii=False,indent=2)); sys.exit(0 if s["available"] else 1)'
