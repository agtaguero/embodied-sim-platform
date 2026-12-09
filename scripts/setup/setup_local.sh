#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
root="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$root/scripts/lib/runtime_paths.sh"
if [[ $# -gt 0 ]]; then
  exec python3 -B "$root/scripts/setup/reproduce.py" "$@"
fi
export UV_PYTHON_DOWNLOADS="${UV_PYTHON_DOWNLOADS:-automatic}"
if [[ -z "${SIM_PLATFORM_PYTHON:-}" ]]; then
  export UV_MANAGED_PYTHON="${UV_MANAGED_PYTHON:-true}"
fi
sim_platform_runtime_paths "$root"
python3 "$root/scripts/setup/bootstrap_tools.py"
cd "$root"
mkdir -p .runtimes/{sources,envs,overlays}
uv_bin="${UV_BIN:-$root/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
sim_platform_node_path "$root"
[ -x .venv/bin/python ] || "$uv_bin" venv --python "${SIM_PLATFORM_PYTHON:-3.10.12}" .venv
"$uv_bin" pip install --python .venv/bin/python --require-hashes \
  -r config/requirements/local.lock.txt -r config/requirements/postgres.lock.txt
cd apps/web
npm ci --cache "$npm_config_cache"
npm run build
echo "安装完成。运行 $root/scripts/run_local.sh"
