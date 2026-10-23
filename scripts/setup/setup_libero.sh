#!/usr/bin/env bash
# All source, dependencies, and setup caches belong to this project.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
uv_bin="${UV_BIN:-$HOME/.local/bin/uv}"
runtime_dir="$project_dir/.runtimes/libero"
source_dir="$project_dir/.runtimes/libero-source"
revision="8f1084e3132a39270c3a13ebe37270a43ece2a01"
upstream="https://github.com/Lifelong-Robot-Learning/LIBERO.git"
local_source="/home/byd/Projects/Isaac-GR00T/external_dependencies/LIBERO"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$project_dir/.cache/uv}"
[[ -x "$uv_bin" ]] || { echo 'Install uv or set UV_BIN to its executable.' >&2; exit 1; }
if [[ ! -d "$source_dir" ]]; then
  source_repository="${LIBERO_SOURCE_REPOSITORY:-$upstream}"
  if [[ -z "${LIBERO_SOURCE_REPOSITORY:-}" && -e "$local_source/.git" ]]; then
    source_repository="$local_source"
  fi
  git clone --no-hardlinks --no-checkout "$source_repository" "$source_dir"
  git -C "$source_dir" checkout --detach "$revision"
fi
if [[ "$(git -C "$source_dir" rev-parse HEAD)" != "$revision" ]]; then
  echo 'Existing private LIBERO checkout differs from the frozen revision; refusing to reset it.' >&2
  exit 1
fi
[[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python "${LIBERO_PYTHON:-3.10}" "$runtime_dir"
"$uv_bin" pip install --python "$runtime_dir/bin/python" --index-url https://download.pytorch.org/whl/cpu 'torch==2.2.2+cpu'
"$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/libero/requirements.txt"
"$uv_bin" pip install --python "$runtime_dir/bin/python" --no-deps --editable "$source_dir"
cd "$project_dir"
"$runtime_dir/bin/python" - <<'PY'
import json
from local_platform.runners.libero import source_identity
print(json.dumps(source_identity(), indent=2))
PY
echo "Installed native LIBERO into $runtime_dir; reference source/assets verified without importing the simulator."
