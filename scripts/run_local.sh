#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
if [ ! -x .venv/bin/python ] || [ ! -f web/dist/index.html ]; then
  echo '请先运行 ./scripts/setup_local.sh'; exit 1
fi
export PYTHONPATH="$root${PYTHONPATH:+:$PYTHONPATH}"
exec .venv/bin/python -m uvicorn local_platform.server:app --host 127.0.0.1 --port "${SIM_PLATFORM_PORT:-8080}"
