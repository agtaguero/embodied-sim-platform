#!/bin/sh
# Install only on a server whose existing embedded etcd member was moved.
set -eu

state=${1:-/var/lib/rancher/k3s}
disk=$state/control-plane-ssd
db=$state/server/db
config=$db/.sim-etcd-disk
member=$disk/etcd/member

# Use the same mount, UUID, filesystem-root and writable checks as containerd.
"$(dirname "$0")/k3d-entrypoint-runtime-disk.sh" "$config" "$disk" "$state"
read -r expected_uuid _ < "$config"
test "$(cat "$disk/.sim-workstation-etcd-disk")" = "$expected_uuid"
test "$(readlink "$db/etcd")" = "../../control-plane-ssd/etcd"
test -d "$disk/etcd"
test ! -L "$disk/etcd"
test -s "$member/snap/db"
set -- "$member/wal/"*.wal
test -s "$1"
disk_device=$(stat -c %d "$disk")
test "$(stat -c %d "$member/snap/db")" = "$disk_device"
test "$(stat -c %d "$1")" = "$disk_device"
