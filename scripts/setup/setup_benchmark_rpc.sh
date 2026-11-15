#!/usr/bin/env bash
# Install only isolated worker transport dependencies, never ML packages/weights.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
runtime_python="${1:-$project_dir/.runtimes/envs/robocasa/bin/python}"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
[[ -x "$runtime_python" ]] || { echo 'Pass the configured RoboCasa Python executable.' >&2; exit 1; }
[[ "$("$runtime_python" -c 'import sys; print("%s.%s" % sys.version_info[:2])')" == 3.11 ]] || {
  echo 'The isolated RoboCasa RPC overlay requires Python 3.11.' >&2; exit 1;
}
overlay="$project_dir/.runtimes/overlays/benchmark-rpc/cp311"
"$uv_bin" pip install --python "$runtime_python" --target "$overlay" --no-deps --link-mode copy \
  'grpcio==1.62.3' 'protobuf==4.25.8'
cd "$project_dir"
PYTHONPATH="$overlay:$project_dir${PYTHONPATH:+:$PYTHONPATH}" "$runtime_python" - <<'PY'
import json
from local_platform.benchmarks.rpc import freeze_rpc_overlay
from local_platform.models.policy_client import PolicyClientV2
print(json.dumps(freeze_rpc_overlay("robocasa", "3.11"), indent=2))
PY
