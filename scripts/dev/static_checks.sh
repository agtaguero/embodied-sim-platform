#!/usr/bin/env bash
# Fast read-only checks: Python lint (ruff.toml), Markdown links and evidence metadata.
# Does not run pytest, the frontend build or any native runtime.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
root="$(sim_platform_root "${BASH_SOURCE[0]}")"
cd "$root"
python="${SIM_PLATFORM_PYTHON_BIN:-$root/.venv/bin/python}"
ruff="$root/.venv/bin/ruff"
if [ ! -x "$python" ] || [ ! -x "$ruff" ]; then
  echo '缺少 .venv 或 ruff；请先运行 ./scripts/setup/setup_local.sh' >&2
  exit 1
fi
status=0
echo '== ruff check (ruff.toml) =='
"$ruff" check --no-cache . || status=1
echo '== Markdown links =='
"$python" scripts/dev/check_doc_links.py || status=1
echo '== Validation evidence =='
"$python" scripts/dev/index_validation.py --check || status=1
exit "$status"
