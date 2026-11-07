#!/usr/bin/env bash
# Project-owned tools and caches. Sourcing this file performs no installation.
sim_platform_installation_dir() {
  local project_root="$1" category="$2" name="$3"
  [[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || return 1
  case "$category" in envs|sources|overlays) ;; *) return 1 ;; esac
  printf '%s/.runtimes/%s/%s\n' "$project_root" "$category" "$name"
}

sim_platform_env_dir() { sim_platform_installation_dir "$1" envs "$2"; }
sim_platform_source_dir() { sim_platform_installation_dir "$1" sources "$2"; }
sim_platform_overlay_dir() { sim_platform_installation_dir "$1" overlays "$2"; }

sim_platform_runtime_environment() {
  local project_root="$1"
  export HOME="${SIM_PLATFORM_RUNTIME_HOME:-$project_root/.local-data/runtime-home}"
  export XDG_CONFIG_HOME="$HOME/.config"
  export XDG_DATA_HOME="$HOME/.local/share"
  unset PYTHONHOME PYTHONSTARTUP PYTHONUSERBASE VIRTUAL_ENV CONDA_PREFIX CONDA_DEFAULT_ENV CONDA_PROMPT_MODIFIER LD_PRELOAD
  # Preserve system CUDA/driver search paths; external library paths require an
  # intentional override instead of leaking from another activated environment.
  local library_path="" library resolved
  local -a library_directories
  if [[ -n "${SIM_PLATFORM_LD_LIBRARY_PATH:-}" ]]; then
    export LD_LIBRARY_PATH="$SIM_PLATFORM_LD_LIBRARY_PATH"
  else
    IFS=: read -r -a library_directories <<< "${LD_LIBRARY_PATH:-}"
    for library in "${library_directories[@]}"; do
      [[ -n "$library" && -d "$library" ]] || continue
      resolved="$(readlink -f -- "$library")" || continue
      case "$resolved" in
        /usr|/usr/*|/lib|/lib/*|/lib64|/lib64/*)
          library_path="${library_path:+$library_path:}$resolved" ;;
      esac
    done
    if [[ -n "$library_path" ]]; then
      export LD_LIBRARY_PATH="$library_path"
    else
      unset LD_LIBRARY_PATH
    fi
  fi
  export PATH="$project_root/.runtimes/tools/bin:$project_root/.runtimes/tools/node/bin:${SIM_PLATFORM_SYSTEM_PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"
  export PYTHONPATH="$project_root"
  export PYTHONNOUSERSITE=1
  export XDG_CACHE_HOME="${XDG_CACHE_HOME:-$project_root/.cache}"
  export MPLCONFIGDIR="${MPLCONFIGDIR:-$project_root/.cache/matplotlib}"
  export TORCH_HOME="${TORCH_HOME:-$project_root/.cache/torch}"
  export CUDA_CACHE_PATH="${CUDA_CACHE_PATH:-$project_root/.cache/nvidia/ComputeCache}"
  export TRITON_CACHE_DIR="${TRITON_CACHE_DIR:-$project_root/.cache/triton}"
  export PIP_CACHE_DIR="${PIP_CACHE_DIR:-$project_root/.cache/pip}"
  export npm_config_cache="${npm_config_cache:-$project_root/.cache/npm}"
  export HUGGINGFACE_HUB_CACHE="${HUGGINGFACE_HUB_CACHE:-${HF_HUB_CACHE:-$project_root/.cache/huggingface/hub}}"
  # Do not synthesize HF_HUB_CACHE: it takes precedence over model adapters that
  # select their verified private snapshot through HUGGINGFACE_HUB_CACHE.
  export HF_XET_CACHE="${HF_XET_CACHE:-$project_root/.cache/huggingface/xet}"
  export HF_DATASETS_CACHE="${HF_DATASETS_CACHE:-$project_root/.cache/huggingface/datasets}"
  # Credentials are never copied. Use explicit HF_TOKEN/HF_TOKEN_PATH when needed.
  export OMNICLIENT_HUB_EXE="$project_root/.runtimes/tools/ov-hub/target/release/hub"
  export OMNICLIENT_HUB_MODE=exclusive
  export OMNICLIENT_HUB_CACHE_DIR="$project_root/.cache/ov/cache/hub"
  export HUB__CACHE__PATH="$OMNICLIENT_HUB_CACHE_DIR"
  export HUB__LOGGING__PATH="$project_root/.local-data/logs/ov/hub"
}

sim_platform_runtime_paths() {
  local project_root="$1"
  # A cached package must never share mutable file inodes with an environment.
  # Reflink clones have independent inodes; hardlinks and symlinks do not.
  case "${UV_LINK_MODE:-copy}" in
    copy|clone) export UV_LINK_MODE="${UV_LINK_MODE:-copy}" ;;
    *) echo "UV_LINK_MODE must be copy or clone; shared hardlink/symlink installs are forbidden." >&2; return 2 ;;
  esac
  sim_platform_runtime_environment "$project_root"
  export UV_CACHE_DIR="${UV_CACHE_DIR:-$project_root/.cache/uv}"
  export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$project_root/.runtimes/python}"
  export UV_PYTHON_DOWNLOADS="${UV_PYTHON_DOWNLOADS:-never}"
  export UV_MANAGED_PYTHON="${UV_MANAGED_PYTHON:-false}"
}

sim_platform_require_uv() {
  if [[ ! -x "$1" ]]; then
    echo "Project uv is missing: $1. Copy an existing uv executable into .runtimes/tools/bin/uv, or explicitly set UV_BIN (UV for OFT). Prepare Python under .runtimes/python before setup; no tools or Python are downloaded automatically." >&2
    return 1
  fi
}

sim_platform_node_path() {
  local node_bin="${SIM_PLATFORM_NODE_BIN_DIR:-$1/.runtimes/tools/node/bin}"
  if [[ ! -x "$node_bin/node" || ! -x "$node_bin/npm" ]]; then
    echo "Project Node.js/npm is missing: $node_bin. Copy an existing Node.js 22+ distribution into .runtimes/tools/node, or explicitly set SIM_PLATFORM_NODE_BIN_DIR." >&2
    return 1
  fi
  export PATH="$node_bin:$PATH"
}
