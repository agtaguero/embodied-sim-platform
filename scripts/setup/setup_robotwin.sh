#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
source_dir="$(sim_platform_source_dir "$project_dir" "robotwin-source")"
runtime_dir="$(sim_platform_env_dir "$project_dir" "robotwin")"
curobo_dir="$(sim_platform_source_dir "$project_dir" "robotwin-curobo-source")"
revision="ea8b21121ebb3cd201ff5b3fe361944ac94eda3f"
curobo_revision="d64c4b005459db10c5dd867d8b30a87d5bda9bdb"
export TORCH_EXTENSIONS_DIR="$project_dir/.cache/robotwin/torch-extensions"
export SETUPTOOLS_SCM_IGNORE_VCS_ROOTS="$curobo_dir"
if [[ ! -d "$source_dir/.git" ]]; then
  git clone --no-checkout https://github.com/RoboTwin-Platform/RoboTwin.git "$source_dir"
  git -C "$source_dir" checkout --detach "$revision"
fi
[[ "$(git -C "$source_dir" rev-parse HEAD)" == "$revision" ]] || { echo 'RoboTwin revision mismatch; refusing to overwrite.' >&2; exit 1; }
git -C "$source_dir" submodule update --init --depth 1
[[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python "${ROBOTWIN_PYTHON:-3.11}" "$runtime_dir"
"$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/robotwin/requirements.lock"
if [[ ! -d "$curobo_dir/.git" ]]; then
  git clone --filter=blob:none --no-checkout https://github.com/NVlabs/curobo.git "$curobo_dir"
  git -C "$curobo_dir" sparse-checkout init --no-cone
  printf '%s\n' '/*' '!/benchmark/' '!/docker/' '!/examples/' '!/images/' '!/tests/' '!/src/curobo/content/assets/' > "$curobo_dir/.git/info/sparse-checkout"
  git -C "$curobo_dir" checkout --detach "$curobo_revision"
fi
[[ "$(git -C "$curobo_dir" rev-parse HEAD)" == "$curobo_revision" ]] || { echo 'cuRobo source revision mismatch.' >&2; exit 1; }
if [[ -n "${ROBOTWIN_CUDA_HOME:-}" ]]; then
  export CUDA_HOME="$ROBOTWIN_CUDA_HOME"
  export PATH="$CUDA_HOME/bin:$PATH"
fi
[[ -x "${CUDA_HOME:-/usr/local/cuda}/bin/nvcc" ]] || { echo 'cuRobo requires a CUDA toolkit; set ROBOTWIN_CUDA_HOME.' >&2; exit 1; }
"$uv_bin" pip install --python "$runtime_dir/bin/python" --no-deps --no-build-isolation --editable "$curobo_dir"
if [[ "${1:-}" == assets ]]; then
  "$runtime_dir/bin/python" "$project_dir/config/runtime-specs/robotwin/download_assets.py" "$source_dir/assets"
elif [[ "${1:-}" == geometry ]]; then
  "$runtime_dir/bin/python" "$project_dir/config/runtime-specs/robotwin/download_assets.py" "$source_dir/assets" --geometry
fi
if [[ -d "$source_dir/assets/embodiments" ]]; then
  (cd "$source_dir" && "$runtime_dir/bin/python" scripts/update_embodiment_config_path.py)
fi
cd "$project_dir"
"$runtime_dir/bin/python" config/runtime-specs/robotwin/generate_catalog.py "$source_dir" "$runtime_dir/tasks.generated.json"
cmp config/runtime-specs/robotwin/tasks.json "$runtime_dir/tasks.generated.json"
"$runtime_dir/bin/python" - <<'PY'
import json, sys
from local_platform.runners.robotwin import runtime_status
status = runtime_status(sys.executable)
print(json.dumps(status, indent=2))
if status['reason'] or not any(t['available'] for t in status['tasks'].values()):
    raise SystemExit(1)
PY
echo 'RoboTwin native runtime installed; see per-task and per-configuration readiness above. All-task execution is a separate acceptance step.'
