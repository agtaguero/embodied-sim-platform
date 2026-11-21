#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
mode="${1:---all}"
if [[ "$mode" == --cosmos && -z "${HF_TOKEN_PATH:-}" ]]; then
  caller_token="${HF_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/huggingface}/token"
  if [[ -f "$caller_token" ]]; then export HF_TOKEN_PATH="$caller_token"; fi
fi
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
runtime_dir="$(sim_platform_env_dir "$project_dir" "policy-groot17")"
source_dir="$(sim_platform_source_dir "$project_dir" "groot17-source")"
revision="dac54b313160c201c450f97df0fd74ebd379c892"
case "$mode" in --all|--environment-only|--assets-only|--cosmos) ;; *) echo 'Usage: setup_groot17.sh [--all|--environment-only|--assets-only|--cosmos]' >&2; exit 1 ;; esac
export UV_LOCK_TIMEOUT="${UV_LOCK_TIMEOUT:-7200}"
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-120}"
export HUGGINGFACE_HUB_CACHE="$project_dir/.cache/hf-groot17"
export HF_HUB_CACHE="$HUGGINGFACE_HUB_CACHE"
if [[ "$mode" == --all || "$mode" == --environment-only ]]; then
  sim_platform_require_uv "$uv_bin"
  if [[ ! -d "$source_dir/.git" ]]; then
    GIT_LFS_SKIP_SMUDGE=1 git clone --no-checkout https://github.com/NVIDIA/Isaac-GR00T.git "$source_dir"
    GIT_LFS_SKIP_SMUDGE=1 git -C "$source_dir" checkout --detach "$revision"
  fi
  [[ "$(git -C "$source_dir" rev-parse HEAD)" == "$revision" ]] || { echo 'Existing GR00T source has a different revision; refusing to reset it.' >&2; exit 1; }
  [[ -z "$(git -C "$source_dir" status --porcelain --untracked-files=no)" ]] || { echo 'GR00T source has tracked modifications; refusing an unversioned runtime.' >&2; exit 1; }
  [[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python 3.12 "$runtime_dir"
  "$runtime_dir/bin/python" "$project_dir/config/runtime-specs/policy-groot17/prepare_environment.py" --project-dir "$project_dir" --uv "$uv_bin" --connections 8
  "$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/config/runtime-specs/policy-groot17/requirements.in"
  PYTHONPATH="$project_dir:$source_dir" HF_HUB_OFFLINE=1 NO_ALBUMENTATIONS_UPDATE=1 "$runtime_dir/bin/python" - <<'PY'
from importlib.metadata import version
import torch, torchvision, flash_attn, gr00t.model, gr00t.policy
from local_platform.rpc import policy_pb2, policy_pb2_grpc
from local_platform.vla.groot17 import RUNTIME_VERSIONS
actual = {name: version(name) for name in RUNTIME_VERSIONS}
assert actual == RUNTIME_VERSIONS, actual
assert torch.version.cuda == "12.8", torch.version.cuda
assert not torch.cuda.is_initialized(), "Import check unexpectedly initialized CUDA"
print("GR00T official imports, gRPC stubs and exact CUDA builds verified; no model or forward pass loaded")
PY
  "$uv_bin" pip freeze --python "$runtime_dir/bin/python" > "$runtime_dir/installed-packages.txt"
fi
if [[ "$mode" != --environment-only ]]; then
  asset_python="${GROOT_ASSET_PYTHON:-$runtime_dir/bin/python}"
  args=()
  [[ "$mode" != --cosmos ]] || args+=(--cosmos)
  "$asset_python" "$project_dir/config/runtime-specs/policy-groot17/prepare_assets.py" --project-dir "$project_dir" "${args[@]}"
fi
