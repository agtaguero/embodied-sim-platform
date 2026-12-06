#!/bin/sh
# Install only on a server whose existing embedded etcd member was moved.
set -eu

state=${1:-/var/lib/rancher/k3s}
disk=$state/control-plane-ssd
db=$state/server/db
config=$db/.sim-etcd-disk
member=$disk/etcd/member

fail() {
    printf 'K3s etcd disk check: %s\n' "$*" >&2
    exit 1
}

# Use the same mount, UUID, filesystem-root and writable checks as containerd.
script=$(readlink -f "$0") || fail "cannot resolve $0"
[ -r "$config" ] || fail "missing disk configuration $config"
guard=$(dirname "$script")/k3d-entrypoint-runtime-disk.sh
# A read-only bind at /bin has no link back to the etcd-only libexec installation.
if [ ! -e "$guard" ] && [ ! -L "$guard" ]; then
    guard=/usr/local/libexec/sim-k3d/k3d-entrypoint-runtime-disk.sh
fi
[ -f "$guard" ] && [ -x "$guard" ] || fail "missing executable disk check $guard"
"$guard" "$config" "$disk" "$state" ||
    fail "mount, UUID or access differs from $config for $disk"
read -r expected_uuid _ < "$config" || [ -n "$expected_uuid" ] || fail "cannot read $config"
[ "$(cat "$disk/.sim-workstation-etcd-disk")" = "$expected_uuid" ] ||
    fail "wrong or missing UUID marker on $disk"
[ "$(readlink "$db/etcd")" = "../../control-plane-ssd/etcd" ] ||
    fail "unexpected member link at $db/etcd"

for directory in "$disk/etcd" "$member" "$member/snap" "$member/wal"; do
    [ -d "$directory" ] && [ ! -L "$directory" ] || fail "expected a member directory at $directory"
done
disk_device=$(stat -Lc %d "$disk") || fail "cannot read device for $disk"
for file in "$member/snap/db" "$member/wal/"*.wal; do
    [ -f "$file" ] && [ ! -L "$file" ] && [ -s "$file" ] ||
        fail "expected a nonempty regular member file at $file"
    [ "$(stat -Lc %d "$file")" = "$disk_device" ] || fail "$file resides outside the enrolled disk"
done
