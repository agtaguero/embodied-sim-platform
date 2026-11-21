#!/usr/bin/env bash
# Complete original metric.py imports without adding a sibling environment path.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
export PYTHONDONTWRITEBYTECODE=1
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
runtime_dir="$(sim_platform_env_dir "$project_dir" "libero")"
[[ -x "$runtime_dir/bin/python" ]] || { echo 'Install the independent LIBERO runtime first.' >&2; exit 1; }
# egl-probe's source distribution needs a native compiler and CMake. Reuse the
# cached standalone tool payload, never another virtual environment's packages.
"$project_dir/.venv/bin/python" - "$project_dir" "${1:-}" <<'PYTOOLS'
import hashlib
from pathlib import Path, PurePosixPath
import shutil
from scripts.setup.bootstrap_tools import wheel as release_wheel
import sys
import tempfile
import zipfile
root = Path(sys.argv[1])
target = root / '.runtimes/tools/cmake-4.0.2'
if not target.exists():
    wheels = sorted((root / '.cache/wheels').glob('*/cmake-4.0.2-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl'))
    wheel = wheels[0] if wheels else release_wheel('cmake', '4.0.2',
        '9d123ea46c0dffe057fcfeaf448f623d6f79211cdd2b32fe779a86833fd3f4d9',
        root / '.cache/wheels/bootstrap', offline=sys.argv[2] == '--offline')
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != '9d123ea46c0dffe057fcfeaf448f623d6f79211cdd2b32fe779a86833fd3f4d9':
        raise ValueError('Cached CMake wheel differs from its locked checksum')
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='cmake-install-') as temporary:
        stage = Path(temporary) / 'payload'
        stage.mkdir()
        with zipfile.ZipFile(wheel) as archive:
            for item in archive.infolist():
                if not item.filename.startswith('cmake/data/') or item.is_dir():
                    continue
                relative = PurePosixPath(item.filename).relative_to('cmake/data')
                if '..' in relative.parts:
                    raise ValueError('CMake archive path leaves the tool directory')
                destination = stage / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, destination.open('xb') as output:
                    shutil.copyfileobj(source, output)
                destination.chmod((item.external_attr >> 16) & 0o777)
        stage.rename(target)
PYTOOLS
export PATH="$project_dir/.runtimes/tools/cmake-4.0.2/bin:$PATH"
# CMake 4 supports the old package without editing its upstream CMakeLists.txt.
export CMAKE_POLICY_VERSION_MINIMUM=3.5
args=(pip install --python "$runtime_dir/bin/python"
  --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
  -c "$project_dir/config/runtime-specs/libero/requirements.txt"
  -r "$project_dir/config/runtime-specs/libero/reference-requirements.txt")
for folder in "$project_dir"/.cache/wheels/*; do
  [[ ! -d "$folder" ]] || args+=(--find-links "$folder")
done
if "$project_dir/.venv/bin/python" "$project_dir/scripts/setup/runtime_installation.py" \
    --install-from-cache "$uv_bin" "${args[@]}"; then
  :
else
  status=$?
  [[ "$status" == 3 && "${1:-}" != --offline ]] || exit "$status"
  "$uv_bin" "${args[@]}"
fi
cd "$project_dir"
"$runtime_dir/bin/python" - <<'PY'
from pathlib import Path
import tempfile
import torch
import torchvision
from local_platform.runners.libero import _configure_source
source = Path('.runtimes/sources/libero-source').resolve()
assert torch.__version__ == '2.2.2+cpu' and torch.version.cuda is None
assert torchvision.__version__ == '0.17.2+cpu'
with tempfile.TemporaryDirectory(prefix='libero-reference-import-') as directory:
    _configure_source(Path(directory), str(source))
    import libero.lifelong.metric as metric
    assert Path(metric.__file__).resolve() == source / 'libero/lifelong/metric.py'
    print({'metric': str(Path(metric.__file__).resolve()), 'torch': torch.__version__,
           'environment_constructed': False, 'model_loaded': False})
PY
