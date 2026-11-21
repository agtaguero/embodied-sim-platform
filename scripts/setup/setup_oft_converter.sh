#!/usr/bin/env bash
# Independent CPU-only conversion environment. Prefer installed packages/cache.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
uv_bin="${UV_BIN:-${UV:-$project_dir/.runtimes/tools/bin/uv}}"
sim_platform_require_uv "$uv_bin"
runtime_dir="$(sim_platform_env_dir "$project_dir" "oft-converter")"
base_python="${OFT_CONVERTER_BASE_PYTHON:-$UV_PYTHON_INSTALL_DIR/cpython-3.12.14-linux-x86_64-gnu/bin/python3.12}"
requirements="$project_dir/config/runtime-specs/policy-oft/converter-requirements.txt"
export UV_LINK_MODE=copy
if [[ ! -x "$base_python" && -z "${OFT_CONVERTER_BASE_PYTHON:-}" && "${OFT_CONVERTER_OFFLINE_ONLY:-0}" != 1 ]]; then
  "$uv_bin" python install 3.12.14
fi
[[ -x "$base_python" ]] || { echo "Missing project converter Python: $base_python" >&2; exit 1; }
if [[ ! -x "$runtime_dir/bin/python" ]]; then
  "$uv_bin" venv --python "$base_python" "$runtime_dir"
fi

# Existing wheel directories supplement uv's existing package cache. No download
# is attempted until a complete offline resolution has failed.
links=()
while IFS= read -r -d '' directory; do
  links+=(--find-links "$directory")
done < <("$base_python" -I -c 'from pathlib import Path; import sys
root=Path(sys.argv[1])
directories={p.parent for scope in (root/".cache/wheels",root/".cache/downloads") if scope.is_dir() for p in scope.rglob("*.whl") if p.is_file()}
for path in sorted(directories): sys.stdout.buffer.write(str(path).encode()+b"\0")' "$project_dir")
cache_status=0
"$base_python" -I "$project_dir/scripts/setup/runtime_installation.py" --install-from-cache \
  "$uv_bin" pip install --python "$runtime_dir/bin/python" "${links[@]}" -r "$requirements" || cache_status=$?
if [[ "$cache_status" != 0 ]]; then
  # The helper reserves exit 3 for an explicit missing cached package. Resolver,
  # permission, disk and install failures must never turn into network attempts.
  [[ "$cache_status" == 3 ]] || exit "$cache_status"
  if [[ "${OFT_CONVERTER_OFFLINE_ONLY:-0}" == 1 ]]; then
    echo "Converter dependencies are incomplete in the local cache; offline-only setup stopped." >&2
    exit 1
  fi
  # Keep CPU Torch on its official index; other packages use the normal index.
  # Separate resolution avoids substituting PyPI's CUDA Torch build.
  torch_spec="$(sed -n '/^torch==/p' "$requirements")"
  mapfile -t extra_specs < <(sed '/^#/d;/^$/d;/^torch==/d' "$requirements")
  "$uv_bin" pip install --python "$runtime_dir/bin/python" "${links[@]}" "$torch_spec" --index-url https://download.pytorch.org/whl/cpu
  "$uv_bin" pip install --python "$runtime_dir/bin/python" "${links[@]}" "${extra_specs[@]}" --index-url https://pypi.org/simple
fi
"$runtime_dir/bin/python" -I -c 'from pathlib import Path; import sys,torch,safetensors,numpy
root=Path(sys.prefix); expected=Path(sys.argv[1]); assert root==expected,(root,expected)
assert torch.__version__=="2.7.1+cpu" and torch.version.cuda is None
assert safetensors.__version__=="0.8.0"
assert numpy.__version__=="1.26.4"
assert all(Path(module.__file__).is_relative_to(root) for module in (torch,safetensors,numpy))
assert not any("/.runtimes/envs/" in path and not Path(path).is_relative_to(root) for path in sys.path)
print("OFT CPU converter ready:",root)' "$runtime_dir"
