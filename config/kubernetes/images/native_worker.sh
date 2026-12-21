#!/bin/sh
# Called only when building an image. Both Orbax and Torch resolve the worker by UID.
set -eu
getent group 1000 >/dev/null || groupadd -g 1000 simworker
getent passwd 1000 >/dev/null || useradd -N -M -l -u 1000 -g 1000 -d /tmp -s /bin/false simworker
