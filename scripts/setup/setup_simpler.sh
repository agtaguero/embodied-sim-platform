#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
source_dir="$(sim_platform_source_dir "$project_dir" "simpler-source")"
runtime_dir="$(sim_platform_env_dir "$project_dir" "simpler")"
revision="eddb5690749a1e34267807c0f7b5eede323918d7"
install_cached() {
  local status=0
  "$project_dir/.venv/bin/python" "$project_dir/scripts/setup/runtime_installation.py" --install-from-cache "$@" || status=$?
  if [[ "$status" -eq 3 ]]; then
    "$@"
  elif [[ "$status" -ne 0 ]]; then
    return "$status"
  fi
}
initialize_tools() {
  "$project_dir/.venv/bin/python" -m local_platform.native_runtime_tools --project-root "$project_dir" --runtime simpler --initialize
}
if [[ "${1:-}" == '--evaluation-only' && "$#" -eq 1 ]]; then
  [[ -x "$runtime_dir/bin/python" ]] || { echo 'Prepare the independent Simpler environment first.' >&2; exit 1; }
  install_cached "$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/simpler/evaluation-requirements.lock"
  initialize_tools
  exit
elif [[ "$#" -ne 0 ]]; then
  echo 'Usage: setup_simpler.sh [--evaluation-only]' >&2
  exit 2
fi
if [[ ! -d "$source_dir/.git" ]]; then
  git clone --no-checkout https://github.com/simpler-env/SimplerEnv.git "$source_dir"
  git -C "$source_dir" checkout --detach "$revision"
fi
[[ "$(git -C "$source_dir" rev-parse HEAD)" == "$revision" ]] || { echo 'Simpler source revision mismatch; refusing to overwrite.' >&2; exit 1; }
git -C "$source_dir" submodule update --init --depth 1
[[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python "${SIMPLER_PYTHON:-3.10}" "$runtime_dir"
install_cached "$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/simpler/requirements.txt"
install_cached "$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/simpler/evaluation-requirements.lock"
"$uv_bin" pip install --python "$runtime_dir/bin/python" --offline --no-deps --no-build-isolation --editable "$source_dir/ManiSkill2_real2sim" --editable "$source_dir"
initialize_tools
cd "$project_dir"
"$runtime_dir/bin/python" config/runtime-specs/simpler/generate_catalog.py "$source_dir" "$runtime_dir/tasks.generated.json"
cmp config/runtime-specs/simpler/tasks.json "$runtime_dir/tasks.generated.json"
"$runtime_dir/bin/python" config/runtime-specs/simpler/generate_protocols.py "$source_dir" "$runtime_dir/protocols.generated.json"
cmp config/runtime-specs/simpler/protocol-presets.json "$runtime_dir/protocols.generated.json"
"$runtime_dir/bin/python" - <<'PY'
import json, sys
from local_platform.runners.simpler import runtime_status
status = runtime_status(sys.executable)
print(json.dumps(status, indent=2))
if status['reason']:
    raise SystemExit(1)
PY
echo 'SimplerEnv runtime installed; actual task rollouts must be validated separately.'
