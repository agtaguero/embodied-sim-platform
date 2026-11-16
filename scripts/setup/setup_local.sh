#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
root="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$root/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$root"
cd "$root"
uv_bin="${UV_BIN:-$root/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
sim_platform_node_path "$root"
[ -x .venv/bin/python ] || "$uv_bin" venv --python "${SIM_PLATFORM_PYTHON:-3.10}" .venv
"$uv_bin" pip install --python .venv/bin/python --require-hashes -r config/requirements/local.lock.txt
cd apps/web
npm ci --cache "$npm_config_cache"
npm run build
echo "安装完成。运行 $root/scripts/run_local.sh"
