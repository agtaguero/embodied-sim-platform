#!/usr/bin/env bash
# Locate the project from a script's physical path, independent of the caller's cwd.
sim_platform_root() {
  local candidate
  candidate="$(dirname -- "$(readlink -f -- "$1")")" || return 1
  while [[ "$candidate" != / ]]; do
    if [[ -f "$candidate/.sim-platform-root" ]] ||
       [[ -d "$candidate/local_platform" && -d "$candidate/scripts" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
    candidate="$(dirname -- "$candidate")"
  done
  echo "Cannot locate the sim-platform project root from $1" >&2
  return 1
}
