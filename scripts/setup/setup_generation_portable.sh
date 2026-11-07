#!/usr/bin/env bash
# Install a new isolated runtime only; never upgrade benchmark/shared runtimes.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
engine="${1:-}"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
case "$engine" in mujoco|isaacsim) ;; *) echo 'Usage: setup_generation_portable.sh [mujoco|isaacsim]' >&2; exit 2;; esac
runtime_dir="$(sim_platform_env_dir "$project_dir" "generation-portable-$engine")"
sim_platform_require_uv "$uv_bin"
[[ ! -e "$runtime_dir" ]] || { echo "Refusing to mutate existing runtime: $runtime_dir" >&2; exit 1; }
"$uv_bin" venv --python 3.12 "$runtime_dir"
if [[ "$engine" == isaacsim ]]; then
  echo 'Isaac Sim includes a large Kit/RTX distribution. Existing uv cache is reused.'
  # Reuse the checked-in transitive lock, but install into the NEW destination.
  # --frozen never rewrites the existing benchmark/retired-runtime specification.
  UV_PROJECT_ENVIRONMENT="$runtime_dir" "$uv_bin" sync --frozen \
    --project "$project_dir/config/runtime-specs/isaacsim62" --python "$runtime_dir/bin/python"
else
  "$uv_bin" pip install --python "$runtime_dir/bin/python" \
    -r "$project_dir/config/runtime-specs/generation-portable/requirements-mujoco.txt"
fi
"$uv_bin" pip check --python "$runtime_dir/bin/python"
echo "Installed new isolated runtime: $runtime_dir"
printf 'Configure settings.json: runtimes.generation-%s.python = %s\n' "$engine" "$runtime_dir/bin/python"
echo 'Native manipulation/RGB validation remains required before enabling a recipe.'
