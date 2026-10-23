#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
root="$(sim_platform_root "${BASH_SOURCE[0]}")"
cd "$root"
export UV_CACHE_DIR="$root/.cache/uv"
if ! command -v node >/dev/null && [ -d "$HOME/.nvm/versions/node" ]; then
  node_bin="$(find "$HOME/.nvm/versions/node" -mindepth 2 -maxdepth 2 -type d -name bin | sort -V | tail -n 1)"
  export PATH="$node_bin:$PATH"
fi
if command -v uv >/dev/null; then
  [ -x .venv/bin/python ] || uv venv --python python3 .venv
  uv pip install --python .venv/bin/python -r config/requirements/local.lock.txt
elif [ -x "$HOME/.local/bin/uv" ]; then
  [ -x .venv/bin/python ] || "$HOME/.local/bin/uv" venv --python python3 .venv
  "$HOME/.local/bin/uv" pip install --python .venv/bin/python -r config/requirements/local.lock.txt
else
  [ -x .venv/bin/python ] || python3 -m venv .venv
  .venv/bin/python -m pip install -r config/requirements/local.lock.txt
fi
command -v node >/dev/null || { echo '请安装 Node.js 22 或更新版本以构建前端。'; exit 1; }
cd apps/web
npm ci --cache "$root/.cache/npm"
npm run build
echo "安装完成。运行 $root/scripts/run_local.sh"
