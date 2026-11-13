#!/usr/bin/env bash
# Install a new isolated runtime only; never upgrade benchmark/shared runtimes.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
runtime_dir="$(sim_platform_env_dir "$project_dir" "capture-mujoco")"
sim_platform_require_uv "$uv_bin"
[[ ! -e "$runtime_dir" ]] || { echo "Refusing to mutate existing runtime: $runtime_dir" >&2; exit 1; }
"$uv_bin" venv --python 3.12 "$runtime_dir"
"$uv_bin" pip install --python "$runtime_dir/bin/python" \
  -r "$project_dir/config/runtime-specs/capture-mujoco/requirements.txt"
"$uv_bin" pip check --python "$runtime_dir/bin/python"
echo "Installed new isolated runtime: $runtime_dir"
printf 'Configure settings.json: runtimes.generation-mujoco.python = %s\n' "$runtime_dir/bin/python"
echo 'Independent manual capture protocol/RGB validation remains required.'
