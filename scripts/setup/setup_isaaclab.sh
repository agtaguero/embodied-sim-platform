#!/usr/bin/env bash
# Install the tested single-environment native Cartpole runtime, not a full
# Isaac Lab training/development workspace. Never modify the base Sim runtime.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
runtime_dir="$(sim_platform_env_dir "$project_dir" "isaaclab")"
base_dir="$(sim_platform_env_dir "$project_dir" "isaacsim-6.2")"
source_dir="$(sim_platform_source_dir "$project_dir" "isaaclab-source")"
sim_platform_require_uv "$uv_bin"
if [[ ! -x "$base_dir/bin/python" ]]; then
  echo 'First install the pinned base with scripts/setup/setup_runtimes.sh isaacsim-6.2.' >&2
  exit 1
fi
"$base_dir/bin/python" - "$project_dir" "$source_dir" <<'PY'
import importlib.metadata as m, json, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from scripts.setup.bootstrap_tools import checkout
assert sys.version_info[:2] == (3, 12), 'The base must use Python 3.12'
for name, version in {'isaacsim':'6.2.0.0','newton':'1.6.1','torch':'2.11.0'}.items():
    assert m.version(name) == version, f'{name} must be {version}'
spec = json.loads((root / 'config/runtime-specs/isaaclab/source.json').read_text())
checkout(spec['repository'], spec['revision'], Path(sys.argv[2]))
PY
if [[ ! -x "$runtime_dir/bin/python" ]]; then
  "$uv_bin" venv --python "$base_dir/bin/python" "$runtime_dir"
fi
if [[ ! -f "$runtime_dir/.base-runtime-copied" ]]; then
  # Independent files (or copy-on-write reflinks), never hardlinks or
  # --system-site-packages. This saves re-downloading the 23 GB Kit stack.
  mkdir -p "$runtime_dir/lib/python3.12/site-packages"
  cp -a --reflink=auto "$base_dir/lib/python3.12/site-packages/." "$runtime_dir/lib/python3.12/site-packages/"
  printf '%s\n' 'Independent Isaac Sim 6.2.0.0 site-packages snapshot; no system-site-packages.' > "$runtime_dir/.base-runtime-copied"
fi
"$uv_bin" pip install --python "$runtime_dir/bin/python" --index-url https://pypi.org/simple \
  -r "$project_dir/config/runtime-specs/isaaclab/requirements.txt"
source_packages=(isaaclab isaaclab_assets isaaclab_contrib isaaclab_newton isaaclab_ov isaaclab_physx isaaclab_rl isaaclab_tasks isaaclab_visualizers)
source_args=()
for package in "${source_packages[@]}"; do source_args+=(--editable "$source_dir/source/$package"); done
"$uv_bin" pip install --python "$runtime_dir/bin/python" --no-deps --index-url https://pypi.org/simple "${source_args[@]}"
"$uv_bin" pip check --python "$runtime_dir/bin/python"
cd "$project_dir"
"$runtime_dir/bin/python" - <<'PY'
import hashlib,json,os,urllib.request
from pathlib import Path
root=Path.cwd()
manifest=json.loads((root/'config/runtime-specs/isaaclab/source.json').read_text())
for entry in manifest['assets']:
    path=root/'.runtimes/assets/isaaclab'/entry['path']
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == entry['sha256']:
        continue
    path.parent.mkdir(parents=True,exist_ok=True)
    with urllib.request.urlopen(entry['url'],timeout=60) as response:
        data=response.read(16*1024*1024)
    if hashlib.sha256(data).hexdigest() != entry['sha256']:
        raise RuntimeError(f"Official asset hash differs: {entry['url']}")
    temporary=path.with_name(path.name+'.download')
    temporary.write_bytes(data)
    os.replace(temporary,path)
from local_platform.runners.isaaclab import source_identity
print(json.dumps(source_identity(),indent=2))
PY
echo "Installed pinned native Cartpole runtime into $runtime_dir. GPU reset/step and recording still require host verification."
