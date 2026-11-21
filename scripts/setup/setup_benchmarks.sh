#!/usr/bin/env bash
# Isolated native benchmarks; runtime assets only, no demonstration datasets.
set -euo pipefail
source "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../lib/project_root.sh"
project_dir="$(sim_platform_root "${BASH_SOURCE[0]}")"
source "$project_dir/scripts/lib/runtime_paths.sh"
sim_platform_runtime_paths "$project_dir"
selection="${1:-all}"
case "$selection" in
  all) benchmarks=(libero simpler maniskill robocasa robotwin robodojo) ;;
  robocasa|libero|robotwin|maniskill|simpler|robodojo) benchmarks=("$selection") ;;
  *) echo 'Usage: setup_benchmarks.sh [all|robocasa|libero|robotwin|maniskill|simpler|robodojo]' >&2; exit 2 ;;
esac
failed=()
for benchmark in "${benchmarks[@]}"; do
  case "$benchmark" in
    robodojo) install_command=("$project_dir/.venv/bin/python" "$project_dir/scripts/setup/native_materials.py" robodojo) ;;
    robocasa|robotwin) install_command=("$project_dir/scripts/setup/setup_$benchmark.sh" assets) ;;
    maniskill) install_command=("$project_dir/scripts/setup/setup_maniskill.sh" --cuda --assets all) ;;
    *) install_command=("$project_dir/scripts/setup/setup_$benchmark.sh") ;;
  esac
  if ! "${install_command[@]}"; then
    failed+=("$benchmark")
    echo "$benchmark installation incomplete; continuing independent benchmarks." >&2
  fi
done
if ((${#failed[@]})); then
  echo "Incomplete benchmark installations: ${failed[*]}" >&2
  exit 1
fi
