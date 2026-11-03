#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/lib/project_root.sh"
root="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$root/scripts/lib/runtime_paths.sh"
sim_platform_runtime_environment "$root"
cd "$root"
if [ ! -x .venv/bin/python ] || [ ! -f apps/web/dist/index.html ]; then
  echo '请先运行 ./scripts/setup/setup_local.sh'; exit 1
fi
export PYTHONPATH="$root"
exec .venv/bin/python -m uvicorn local_platform.server:app --host 127.0.0.1 --port "${SIM_PLATFORM_PORT:-8080}"
