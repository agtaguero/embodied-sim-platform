#!/bin/sh
# Verify the exact mounted stores before K3s starts.
set -eu

config=${1:-/etc/sim-platform-runtime-disk}
runtime=${2:-/var/lib/rancher/k3s/agent/containerd}
state=${3:-/var/lib/rancher/k3s}

fail() {
    printf 'K3s runtime disk check: %s\n' "$*" >&2
    exit 1
}

[ -r "$config" ] || fail "cannot read $config"
IFS=' ' read -r runtime_uuid runtime_root state_uuid input_root extra < "$config" || [ -n "$state_uuid" ] || fail "incomplete disk configuration at $config"
[ -n "$runtime_uuid" ] && [ -n "$state_uuid" ] && [ -z "$extra" ] && [ "$runtime_uuid" != "$state_uuid" ] ||
    fail "invalid disk UUIDs or fields at $config"
case "$runtime_root" in /*) ;; *) fail "expected an absolute filesystem root in $config" ;; esac

verify_mount() {
    path=$1 expected_uuid=$2 expected_root=${3:-}
    device=$(awk -v path="$path" -v root="$expected_root" '
        $5 == path {
            count++
            if (root != "" && $4 != root || $6 !~ /(^|,)rw(,|$)/) exit 1
            for (i = 7; i < NF; i++) if ($i == "-" && $(i+3) ~ /(^|,)rw(,|$)/) {
                print $3; writable = 1
            }
        } END { if (count != 1 || !writable) exit 1 }
    ' /proc/self/mountinfo) || fail "expected one writable mount with root $expected_root at $path"
    physical=$(readlink -f "/sys/dev/block/$device") || fail "cannot resolve device $device for $path"
    actual=$(blkid -s UUID -o value "/dev/${physical##*/}") || fail "cannot read device UUID for $path"
    [ "$actual" = "$expected_uuid" ] || fail "unexpected device UUID at $path"
}

verify_mount "$runtime" "$runtime_uuid" "$runtime_root"
verify_mount "$state" "$state_uuid"
if [ "$runtime" = "$state/agent/containerd" ]; then
    verify_mount "$state/isolated-inputs" "$runtime_uuid" "${input_root:-/sim-platform-isolated-inputs}"
fi
