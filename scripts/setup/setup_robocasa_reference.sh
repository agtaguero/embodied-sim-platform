#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
export PYTHONDONTWRITEBYTECODE=1
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
sim_platform_require_uv "$uv_bin"
runtime_dir="$(sim_platform_env_dir "$project_dir" "robocasa")"
source_dir="$(sim_platform_source_dir "$project_dir" "openpi-robocasa-source")"
[[ -x "$runtime_dir/bin/python" && -f "$source_dir/installation.json" ]] || {
  echo 'Install the independent RoboCasa runtime and locked OpenPI source first.' >&2
  exit 1
}
args=(pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/robocasa/reference-requirements.txt")
for folder in "$project_dir"/.cache/wheels/*; do
  [[ ! -d "$folder" ]] || args+=(--find-links "$folder")
done
# Copy mode is set by runtime_paths.sh: installed packages share no mutable
# files with another virtual environment or the reusable package cache.
if ! "$uv_bin" "${args[@]}" --offline; then
  [[ "${1:-}" != --offline ]] || exit 1
  "$uv_bin" "${args[@]}"
fi
cd "$project_dir"
"$runtime_dir/bin/python" - "$source_dir" <<'PY'
import importlib.metadata as metadata
import sys
import tempfile
import os
import imageio_ffmpeg
import imageio.v2 as imageio
import numpy as np
from pathlib import Path
source = Path(sys.argv[1])
os.environ.setdefault('IMAGEIO_FFMPEG_EXE', imageio_ffmpeg.get_ffmpeg_exe())
sys.path.insert(0, str(source / 'packages/openpi-client/src'))
from openpi_client import image_tools, websocket_client_policy
import tyro
import torch
assert torch.__version__ == "2.7.1+cpu" and torch.version.cuda is None
with tempfile.TemporaryDirectory(prefix='robocasa-video-') as directory:
    video = Path(directory) / 'probe.mp4'
    imageio.mimwrite(video, [np.zeros((32, 32, 3), dtype=np.uint8)], fps=20)
    with imageio.get_reader(video) as reader:
        assert reader.get_data(0).shape == (32, 32, 3)
print({'native_python': sys.executable, 'client_source': str(Path(image_tools.__file__).resolve()),
       'tyro': metadata.version('tyro'), 'torch': torch.__version__,
       'model_imported': 'jax' in sys.modules})
PY
