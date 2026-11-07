#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
source_dir="$(sim_platform_source_dir "$project_dir" "robocasa-source")"
suite_dir="$(sim_platform_source_dir "$project_dir" "robocasa-robosuite-source")"
runtime_dir="$(sim_platform_env_dir "$project_dir" "robocasa")"
revision="2ce1aecdd76e29b52d32fdb160436c5a3e230b07"
suite_revision="5ce6643f3092639d08f7b0f90ed1c6a84f50552c"
export MUJOCO_GL=egl
if [[ ! -d "$source_dir/.git" ]]; then
  git clone --no-checkout https://github.com/robocasa/robocasa.git "$source_dir"
  git -C "$source_dir" checkout --detach "$revision"
fi
[[ "$(git -C "$source_dir" rev-parse HEAD)" == "$revision" ]] || { echo 'RoboCasa source revision mismatch; refusing to overwrite.' >&2; exit 1; }
if [[ ! -d "$suite_dir/.git" ]]; then
  git clone --no-hardlinks --no-checkout "${ROBOCASA_ROBOSUITE_REPOSITORY:-https://github.com/ARISE-Initiative/robosuite.git}" "$suite_dir"
  git -C "$suite_dir" checkout --detach "$suite_revision"
fi
[[ "$(git -C "$suite_dir" rev-parse HEAD)" == "$suite_revision" ]] || { echo 'robosuite source revision mismatch.' >&2; exit 1; }
[[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python "${ROBOCASA_PYTHON:-3.11}" "$runtime_dir"
"$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/robocasa/requirements.txt"
"$uv_bin" pip install --python "$runtime_dir/bin/python" --no-deps --editable "$suite_dir" --editable "$source_dir"
bash "$project_dir/scripts/setup/setup_benchmark_rpc.sh" "$runtime_dir/bin/python"
if [[ -n "${ROBOCASA_ASSET_SOURCE:-}" ]]; then
  "$runtime_dir/bin/python" "$project_dir/config/runtime-specs/robocasa/link_assets.py" "$ROBOCASA_ASSET_SOURCE" "$source_dir/robocasa/models/assets"
elif [[ "${1:-}" == assets ]]; then
  cd "$source_dir"
  printf 'y\n' | "$runtime_dir/bin/python" -m robocasa.scripts.download_kitchen_assets --types all
fi
cd "$project_dir"
"$runtime_dir/bin/python" config/runtime-specs/robocasa/generate_catalog.py "$source_dir" "$runtime_dir/tasks.generated.json"
cmp config/runtime-specs/robocasa/tasks.json "$runtime_dir/tasks.generated.json"
"$runtime_dir/bin/python" - <<'PY'
import json, sys
from local_platform.runners.robocasa import runtime_status
status = runtime_status(sys.executable)
print(json.dumps(status, indent=2))
if status['reason']:
    raise SystemExit(1)
PY
echo 'RoboCasa365 runtime installed; task execution remains separately validated.'
