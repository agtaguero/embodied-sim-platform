#!/usr/bin/env bash
# Octo 1.0 policy runtime. The simulator remains in its own Simpler environment.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
source_dir="$(sim_platform_source_dir "$project_dir" policy-octo-source)"
runtime_dir="$(sim_platform_env_dir "$project_dir" policy-octo)"
python_base="$project_dir/.runtimes/python/cpython-3.10.12-linux-x86_64-gnu/bin/python3.10"
"$project_dir/.venv/bin/python" - "$project_dir" "$source_dir" <<'PYSOURCE'
import json, sys
from pathlib import Path
from scripts.setup.bootstrap_tools import checkout
source = json.loads((Path(sys.argv[1]) / 'config/runtime-specs/policy-octo/source.json').read_text())
checkout(source['repository'], source['revision'], Path(sys.argv[2]))
PYSOURCE
[[ -x "$python_base" ]] || "$uv_bin" python install 3.10.12
[[ "$(git -C "$source_dir" rev-parse HEAD)" == '653c54acde686fde619855f2eac0dd6edad7116b' ]] || { echo 'Octo source revision differs.' >&2; exit 1; }
git -C "$source_dir" diff --quiet HEAD -- || { echo 'Octo tracked source has modifications.' >&2; exit 1; }
[[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python "$python_base" "$runtime_dir"
"$runtime_dir/bin/python" -I -c 'import sys; assert sys.version_info[:3] == (3,10,12), sys.version'
export UV_LINK_MODE=copy
install_command=("$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/policy-octo/requirements.lock")
# This is an installation-package cache, not another environment's libraries.
# The large compatible CUDA wheels are already retained here after cache slimming.
wheelhouse="$project_dir/.cache/wheels/robodojo-pi05"
if [[ -d "$wheelhouse" ]]; then
  install_command+=(--find-links "$wheelhouse")
fi
offline_status=0
"$project_dir/.venv/bin/python" "$project_dir/scripts/setup/runtime_installation.py" --install-from-cache "${install_command[@]}" || offline_status=$?
if [[ "$offline_status" -eq 3 ]]; then
  "${install_command[@]}"
elif [[ "$offline_status" -ne 0 ]]; then
  exit "$offline_status"
fi
# Build tools are already pinned in this environment; do not create an unbound build environment.
"$uv_bin" pip install --python "$runtime_dir/bin/python" --offline --no-deps --no-build-isolation --editable "$source_dir"
"$runtime_dir/bin/python" -I - <<'PY'
import importlib.metadata as metadata
import json, sys
print(json.dumps({'python': sys.executable, 'prefix': sys.prefix, 'base_prefix': sys.base_prefix,
    'packages': {name: metadata.version(name) for name in ('octo','jax','jaxlib','flax','tensorflow','orbax-checkpoint','tensorstore','nvidia-cudnn-cu12')},
    'validation_status': 'INSTALLATION_ONLY_NATIVE_INFERENCE_NOT_VERIFIED'}, indent=2))
PY
