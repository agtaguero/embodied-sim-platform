#!/bin/sh
# Installed after k3d-entrypoint-cgroupv2.sh on the single-node server.
# k3s (including etcd), containerd and kubelet-managed Pods are siblings.
set -eu

groups=/sys/fs/cgroup
mode=${1:-apply}
case "$mode" in apply|check) ;; *) exit 2 ;; esac

# mountinfo gives the mounted partition. blk-throttle charges the whole disk.
device_for_mount() {
    partition=$(awk -v target="$1" '$5 == target {print $3; exit}' /proc/self/mountinfo)
    [ -n "$partition" ] || return 1
    device=/sys/dev/block/$partition
    if [ -f "$device/partition" ]; then
        cat "$device/../dev"
    else
        cat "$device/dev"
    fi
}

budget() {
    group=$1 device_id=$2
    shift 2
    limit=$groups/$group/io.max
    if [ "$mode" = apply ]; then
        printf '%s %s\n' "$device_id" "$*" > "$limit"
    fi
    awk -v dev="$device_id" -v limits="$*" '
        $1 == dev {
            count = split(limits, required, " ")
            for (i = 1; i <= count; i++) {
                found = 0
                for (j = 2; j <= NF; j++) if ($j == required[i]) found = 1
                if (!found) exit 1
            }
            matched = 1
        }
        END { if (!matched) exit 1 }
    ' "$limit" || { echo "Unexpected I/O limits in $limit for $device_id" >&2; exit 1; }
}

grep -qw io "$groups/cgroup.subtree_control" || { echo "Missing delegated cgroup v2 I/O controller" >&2; exit 1; }
grep -qw memory "$groups/cgroup.subtree_control" || {
    printf 'K3s startup requires the delegated cgroup v2 memory controller\n' >&2
    exit 1
}
state_device=$(device_for_mount /var/lib/rancher/k3s) || { echo "Cannot resolve K3s state device" >&2; exit 1; }
scratch_device=$(device_for_mount /var/lib/kubelet) || { echo "Cannot resolve kubelet scratch device" >&2; exit 1; }
if [ "$mode" = apply ]; then
    mkdir -p "$groups/kubepods" "$groups/k3s"
fi

# The server starts in init before it enters k3s. Protect allocations from both
# stages so a system-disk swap-in cannot stall control-plane lease renewal.
for service in init k3s; do
    [ -d "$groups/$service" ] || { echo "Missing service cgroup $groups/$service" >&2; exit 1; }
    swap_limit=$groups/$service/memory.swap.max
    if [ ! -f "$swap_limit" ]; then
        printf 'K3s startup requires cgroup v2 swap accounting at %s\n' "$swap_limit" >&2
        exit 1
    fi
    if [ "$mode" = apply ]; then
        printf '0\n' > "$swap_limit"
    fi
    if [ "$(cat "$swap_limit")" != 0 ]; then
        printf 'Expected a zero swap limit at %s\n' "$swap_limit" >&2
        exit 1
    fi
done

# These are workstation deployment limits. A future node can supply its own hook.
# Limits cover all descendants, including init containers and future Pods.
budget kubepods "$state_device" rbps=67108864 wbps=33554432 riops=600 wiops=300
budget init "$state_device" rbps=50331648 wbps=25165824 riops=400 wiops=200
if [ "$scratch_device" != "$state_device" ]; then
    budget kubepods "$scratch_device" rbps=100663296 wbps=50331648 riops=900 wiops=500
    budget init "$scratch_device" rbps=67108864 wbps=33554432 riops=600 wiops=300
fi
