#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
uv_bin="${UV_BIN:-$HOME/.local/bin/uv}"
runtime_dir="$project_dir/.runtimes/policy-groot17"
source_dir="$project_dir/.runtimes/groot17-source"
revision="dac54b313160c201c450f97df0fd74ebd379c892"
mode="${1:---all}"
case "$mode" in --all|--environment-only|--assets-only|--cosmos) ;; *) echo 'Usage: setup_groot17.sh [--all|--environment-only|--assets-only|--cosmos]' >&2; exit 1 ;; esac
export UV_CACHE_DIR="${UV_CACHE_DIR:-$project_dir/.cache/uv}"
export UV_LOCK_TIMEOUT="${UV_LOCK_TIMEOUT:-7200}"
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-120}"
export HUGGINGFACE_HUB_CACHE="$project_dir/.cache/hf-groot17"
if [[ "$mode" == --all || "$mode" == --environment-only ]]; then
  if [[ ! -d "$source_dir/.git" ]]; then
    GIT_LFS_SKIP_SMUDGE=1 git clone --no-checkout https://github.com/NVIDIA/Isaac-GR00T.git "$source_dir"
    GIT_LFS_SKIP_SMUDGE=1 git -C "$source_dir" checkout --detach "$revision"
  fi
  [[ "$(git -C "$source_dir" rev-parse HEAD)" == "$revision" ]] || { echo 'Existing GR00T source has a different revision; refusing to reset it.' >&2; exit 1; }
  [[ -x "$runtime_dir/bin/python" ]] || "$uv_bin" venv --python 3.12 "$runtime_dir"
  "$uv_bin" pip install --python "$runtime_dir/bin/python" -r "$project_dir/runtime-specs/policy-groot17/requirements.in"
  "$uv_bin" pip install --python "$runtime_dir/bin/python" --no-deps 'https://github.com/Dao-AILab/flash-attention/releases/download/v2.8.3/flash_attn-2.8.3+cu12torch2.9cxx11abiTRUE-cp312-cp312-linux_x86_64.whl#sha256=4e2f9e39313266b1544b68138b15b91ee6221eccf14f7902b7c6620351340810'
  PYTHONPATH="$project_dir:$source_dir" HF_HUB_OFFLINE=1 NO_ALBUMENTATIONS_UPDATE=1 "$runtime_dir/bin/python" -c 'import torch, flash_attn, gr00t.model, gr00t.policy; from local_platform.rpc import policy_pb2, policy_pb2_grpc; assert torch.__version__.startswith("2.9.0"), torch.__version__; assert torch.version.cuda == "12.8", torch.version.cuda; print("GR00T official imports, gRPC stubs and torch/CUDA versions verified; no model/GPU allocation")'
  "$uv_bin" pip freeze --python "$runtime_dir/bin/python" > "$project_dir/runtime-specs/policy-groot17/installed-packages.txt"
fi
if [[ "$mode" != --environment-only ]]; then
  asset_python="${GROOT_ASSET_PYTHON:-$runtime_dir/bin/python}"
  args=()
  [[ "$mode" != --cosmos ]] || args+=(--cosmos)
  "$asset_python" "$project_dir/runtime-specs/policy-groot17/prepare_assets.py" --project-dir "$project_dir" "${args[@]}"
fi
