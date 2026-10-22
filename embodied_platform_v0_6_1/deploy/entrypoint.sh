#!/bin/sh
set -eu
mkdir -p "$HOME" "$XDG_CACHE_HOME"
spec=""; previous=""
for arg in "$@"; do
  if [ "$previous" = "--run-spec" ]; then spec="$arg"; fi
  previous="$arg"
done
if [ -n "$spec" ]; then
  python /opt/platform/check_generator_image.py --manifest /opt/platform/generator-build.json --lock /opt/platform/dependency.lock --run-spec "$spec"
else
  python /opt/platform/check_generator_image.py --manifest /opt/platform/generator-build.json --lock /opt/platform/dependency.lock
fi
exec sim-worker "$@"
