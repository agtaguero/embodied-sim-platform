#!/usr/bin/env bash
# Install only into this project's private runtime directories.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
runtime_name="${1:-cpu}"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
case "$runtime_name" in
  cpu)
    runtime_dir="$(sim_platform_env_dir "$project_dir" "cpu")"
    [[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python 3.12 "$runtime_dir"
    "$uv_bin" pip install --python "$runtime_dir/bin/python" 'numpy==2.2.6' 'gymnasium[mujoco]==1.4.0' 'mujoco==3.16.0' 'pygame==2.6.1'
    ;;
  robosuite)
    runtime_dir="$(sim_platform_env_dir "$project_dir" "robosuite")"
    [[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python 3.11 "$runtime_dir"
    "$uv_bin" pip install --python "$runtime_dir/bin/python" 'numpy==2.2.5' 'mujoco==3.3.1' 'robosuite==1.5.2'
    ;;
  isaacsim-6.2)
    runtime_dir="$(sim_platform_env_dir "$project_dir" "isaacsim-6.2")"
    [[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python 3.12 "$runtime_dir"
    UV_PROJECT_ENVIRONMENT="$runtime_dir" "$uv_bin" sync --project "$project_dir/config/runtime-specs/isaacsim62" --python "$runtime_dir/bin/python"
    ;;
  maniskill)
    runtime_dir="$(sim_platform_env_dir "$project_dir" "maniskill")"
    [[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python 3.12 "$runtime_dir"
    "$uv_bin" pip install --python "$runtime_dir/bin/python" --index-url https://download.pytorch.org/whl/cpu 'torch==2.7.1'
    "$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/maniskill/requirements.txt"
    ;;
  libero)
    exec "$project_dir/scripts/setup/setup_libero.sh"
    ;;
  isaaclab)
    exec "$project_dir/scripts/setup/setup_isaaclab.sh"
    ;;
  *) echo 'Usage: scripts/setup/setup_runtimes.sh [cpu|robosuite|maniskill|libero|isaaclab|isaacsim-6.2]' >&2; exit 2 ;;
esac
echo "Installed into $runtime_dir. Run the system inventory to inspect it."
