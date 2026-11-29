#!/bin/sh
# Install on a server that requires a separately mounted containerd store.
set -eu

config=${1:-/etc/sim-platform-runtime-disk}
runtime=${2:-/var/lib/rancher/k3s/agent/containerd}
state=${3:-/var/lib/rancher/k3s}
IFS=' ' read -r runtime_uuid runtime_root state_uuid extra < "$config"
test -n "$runtime_uuid"
test -n "$state_uuid"
test -z "$extra"
test "$runtime_uuid" != "$state_uuid"

mount_row() {
    awk -v path="$1" '$5 == path {print $3, $4, $6; count++} END {if (count != 1) exit 1}' /proc/self/mountinfo
}

uuid_for() {
    device=$(readlink -f "/sys/dev/block/$1")
    blkid -s UUID -o value "/dev/${device##*/}"
}

row=$(mount_row "$runtime")
set -- $row
test "$2" = "$runtime_root"
case ",$3," in *,rw,*) ;; *) exit 1 ;; esac
test "$(uuid_for "$1")" = "$runtime_uuid"
row=$(mount_row "$state")
set -- $row
test "$(uuid_for "$1")" = "$state_uuid"
