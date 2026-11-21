#!/usr/bin/env bash
# Official inference sources/weights only; no training datasets or optimizer states.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
ROOT="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$ROOT/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$ROOT"
UV="${UV:-${UV_BIN:-$ROOT/.runtimes/tools/bin/uv}}"
sim_platform_require_uv "$UV"
base_python="${OFT_PYTHON:-$UV_PYTHON_INSTALL_DIR/cpython-3.10.12-linux-x86_64-gnu/bin/python3.10}"
OFT_CONVERTER_PYTHON="$ROOT/.runtimes/envs/oft-converter/bin/python"
RUNTIME="$(sim_platform_env_dir "$ROOT" "policy-oft")"
SOURCE="$(sim_platform_source_dir "$ROOT" "oft-source")"
TRANSFORMERS_SOURCE="$(sim_platform_source_dir "$ROOT" "oft-transformers-source")"
CHECKPOINT="$ROOT/.models/oft-libero10"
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

mkdir -p "$ROOT/.runtimes/envs" "$ROOT/.runtimes/sources" "$ROOT/.runtimes/overlays" "$CHECKPOINT"
checkout https://github.com/moojink/openvla-oft.git "$SOURCE" e4287e94541f459edc4feabc4e181f537cd569a8
checkout https://github.com/moojink/transformers-openvla-oft.git "$TRANSFORMERS_SOURCE" bc339d9ad707454c0c115970db43c260067c61ab
if [[ ! -x "$RUNTIME/bin/python" ]]; then
  if [[ ! -x "$base_python" && -z "${OFT_PYTHON:-}" ]]; then "$UV" python install 3.10.12; fi
  "$UV" venv --python "$base_python" "$RUNTIME"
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

# Restricted .pt loading uses an independent CPU Torch >= 2.6 environment;
# the inference runtime remains pinned to Torch 2.2 and IsaacLab is unrelated.
bash "$ROOT/scripts/setup/setup_oft_converter.sh"
"$OFT_CONVERTER_PYTHON" -I \
  "$ROOT/config/runtime-specs/policy-oft/convert_components.py" "$CHECKPOINT"
"$RUNTIME/bin/python" "$ROOT/config/runtime-specs/policy-oft/validate_runtime.py" \
  --source "$SOURCE" --checkpoint "$CHECKPOINT" \
  --output "$RUNTIME/runtime-validation.json"
"$RUNTIME/bin/python" "$ROOT/config/runtime-specs/policy-oft/install_weights.py" "$CHECKPOINT" --manifest
"$UV" pip freeze --python "$RUNTIME/bin/python" > "$RUNTIME/installed-packages.txt"
echo "OFT inference files verified. Runtime registration requires a genuine policy inference test."
