#!/usr/bin/env bash
# Official pi05_libero in a dedicated runtime, with generation-pinned GCS weights.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
uv_bin="${UV_BIN:-$project_dir/.runtimes/tools/bin/uv}"
source_dir="$(sim_platform_source_dir "$project_dir" "openpi-source")"
runtime_dir="$(sim_platform_env_dir "$project_dir" "policy-pi05")"
revision="215abfb217dbac7d5f1273282331b9b1866c0479"
sim_platform_require_uv "$uv_bin"
export UV_LINK_MODE=copy
export UV_PROJECT_ENVIRONMENT="$runtime_dir"
export GIT_LFS_SKIP_SMUDGE=1
# Apply a per-process transport setting, without changing the user's Git config.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.version GIT_CONFIG_VALUE_0=HTTP/1.1
if [[ ! -d "$source_dir" ]]; then
  git clone --no-checkout https://github.com/Physical-Intelligence/openpi.git "$source_dir"
  git -C "$source_dir" checkout --detach "$revision"
fi
[[ "$(git -C "$source_dir" rev-parse HEAD)" == "$revision" ]] || {
  echo 'Existing OpenPI source differs from the frozen revision; refusing to reset it.' >&2; exit 1;
}
[[ -z "$(git -C "$source_dir" status --porcelain --untracked-files=no)" ]] || {
  echo 'OpenPI has tracked local changes; refusing an unversioned model runtime.' >&2; exit 1;
}
"$uv_bin" sync --frozen --no-dev --python 3.11 --project "$source_dir"
"$uv_bin" pip install --python "$runtime_dir/bin/python" --no-deps --require-hashes \
  -r "$project_dir/config/runtime-specs/policy-pi05/transport-requirements.txt"
"$runtime_dir/bin/python" "$project_dir/config/runtime-specs/policy-pi05/verify_runtime.py"
"$runtime_dir/bin/python" "$project_dir/config/runtime-specs/policy-pi05/download_checkpoint.py" \
  --output-dir "$project_dir/.models/pi05-libero"
echo 'Installed official pi05_libero. This does not mark model inference or benchmark evaluation READY.'
