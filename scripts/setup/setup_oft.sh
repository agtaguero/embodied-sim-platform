#!/usr/bin/env bash
# Official inference sources/weights only; no training datasets or optimizer states.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
ROOT="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$ROOT/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$ROOT"
UV="${UV:-${UV_BIN:-$ROOT/.runtimes/tools/bin/uv}}"
sim_platform_require_uv "$UV"
OFT_PYTHON="${OFT_PYTHON:-$ROOT/.runtimes/libero/bin/python}"
OFT_CONVERTER_PYTHON="${OFT_CONVERTER_PYTHON:-$ROOT/.runtimes/isaaclab/bin/python}"
RUNTIME="$ROOT/.runtimes/policy-oft"
SOURCE="$ROOT/.runtimes/oft-source"
TRANSFORMERS_SOURCE="$ROOT/.runtimes/oft-transformers-source"
CHECKPOINT="$ROOT/.models/oft-libero10"
CONVERTER_EXTRA="$ROOT/.runtimes/oft-converter-extra"
export HUGGINGFACE_HUB_CACHE="$ROOT/.cache/huggingface/hub"
export HF_HUB_DISABLE_TELEMETRY=1
export HF_HUB_DISABLE_XET=1
export UV_HTTP_TIMEOUT=120
export UV_CONCURRENT_DOWNLOADS=2

checkout() {
  local repository="$1" destination="$2" revision="$3"
  if [[ ! -d "$destination" ]]; then
    git clone --filter=blob:none --no-checkout "$repository" "$destination"
    git -C "$destination" fetch origin "$revision"
    git -C "$destination" checkout --detach "$revision"
  fi
  [[ "$(git -C "$destination" rev-parse HEAD)" == "$revision" ]]
  [[ -z "$(git -C "$destination" status --porcelain --untracked-files=no)" ]]
}

mkdir -p "$ROOT/.runtimes" "$CHECKPOINT"
checkout https://github.com/moojink/openvla-oft.git "$SOURCE" e4287e94541f459edc4feabc4e181f537cd569a8
checkout https://github.com/moojink/transformers-openvla-oft.git "$TRANSFORMERS_SOURCE" bc339d9ad707454c0c115970db43c260067c61ab
if [[ ! -x "$RUNTIME/bin/python" ]]; then
  "$UV" venv --python "$OFT_PYTHON" "$RUNTIME"
fi
"$RUNTIME/bin/python" -c 'import sys; assert sys.version_info[:2] == (3,10), "OFT requires Python 3.10"'
"$UV" pip install --python "$RUNTIME/bin/python" \
  -r "$ROOT/config/runtime-specs/policy-oft/requirements.txt" --index-url https://pypi.org/simple
"$UV" pip install --python "$RUNTIME/bin/python" --no-deps --editable "$TRANSFORMERS_SOURCE"
"$UV" pip check --python "$RUNTIME/bin/python"
if command -v aria2c >/dev/null 2>&1; then
  "$RUNTIME/bin/python" "$ROOT/config/runtime-specs/policy-oft/install_weights.py" "$CHECKPOINT" \
    --download-mode aria2 --temporary-dir "$ROOT/.cache/downloads/oft"
else
  "$RUNTIME/bin/python" "$ROOT/config/runtime-specs/policy-oft/install_weights.py" "$CHECKPOINT"
fi

# Do not load .pt with Torch 2.2. Use an existing modern Torch interpreter and
# install only safetensors into this project's independent conversion directory.
"$OFT_CONVERTER_PYTHON" -c 'import torch; assert tuple(map(int,torch.__version__.split("+")[0].split(".")[:2])) >= (2,6)'
"$UV" pip install --python "$OFT_CONVERTER_PYTHON" --target "$CONVERTER_EXTRA" \
  --no-deps safetensors==0.8.0 --index-url https://pypi.org/simple
PYTHONPATH="$CONVERTER_EXTRA" "$OFT_CONVERTER_PYTHON" \
  "$ROOT/config/runtime-specs/policy-oft/convert_components.py" "$CHECKPOINT"
"$RUNTIME/bin/python" "$ROOT/config/runtime-specs/policy-oft/validate_runtime.py" \
  --source "$SOURCE" --checkpoint "$CHECKPOINT" \
  --output "$ROOT/config/runtime-specs/policy-oft/runtime-validation.json"
"$RUNTIME/bin/python" "$ROOT/config/runtime-specs/policy-oft/install_weights.py" "$CHECKPOINT" --manifest
"$UV" pip freeze --python "$RUNTIME/bin/python" > "$ROOT/config/runtime-specs/policy-oft/installed-packages.txt"
echo "OFT inference files verified. Runtime registration requires a genuine policy inference test."
