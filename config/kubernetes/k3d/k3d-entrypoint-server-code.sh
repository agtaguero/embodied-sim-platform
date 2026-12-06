#!/bin/sh
# Keep the enrolled workstation's K3s executable off the system disk at runtime.
set -eu

binary=/bin/k3s
pages=/run/sim-platform-k3s-code

fail() {
    printf 'K3s executable mount: %s\n' "$*" >&2
    exit 1
}

mounted() {
    awk -v path="$1" '$5 == path { found = 1 } END { exit !found }' /proc/self/mountinfo
}

verify() {
    for path in "$1" "$2"; do
        awk -v path="$path" '
            $5 == path {
                if ($6 !~ /(^|,)ro(,|$)/ || $6 !~ /(^|,)nosuid(,|$)/ ||
                    $6 !~ /(^|,)nodev(,|$)/ || $6 ~ /(^|,)noexec(,|$)/) exit 1
                for (i = 7; i < NF; i++)
                    if ($i == "-" && $(i+1) == "tmpfs" && $(i+2) == "sim-platform-k3s-code" &&
                        $(i+3) ~ /(^|,)noswap(,|$)/) found = 1
            }
            END { if (!found) exit 1 }
        ' /proc/self/mountinfo || fail "expected a read-only executable noswap tmpfs at $path"
    done
    [ "$(stat -Lc '%d:%i:%u:%a' "$1/k3s")" = "$(stat -Lc '%d:%i:%u:%a' "$2")" ] || fail "binary at $2 differs from the enrolled tmpfs inode"
    [ "$(stat -Lc '%u:%a' "$2")" = '0:555' ] || fail "expected owner 0 and mode 0555 on $2"
}

prepare() {
    source=$1 directory=$2 target=$3
    if mounted "$directory" || mounted "$target"; then
        verify "$directory" "$target"
        return
    fi
    [ -f "$source" ] || fail "expected a regular executable source at $source"
    [ ! -L "$source" ] || fail "refusing a symlink source at $source"
    [ -x "$source" ] || fail "missing execute permission on $source"
    [ "$(readlink -f "$directory")" = "$directory" ] || fail "expected a canonical directory at $directory"
    [ -z "$(ls -A "$directory")" ] || fail "expected an empty directory at $directory"
    [ "$(stat -Lc '%u:%a' "$directory")" = '0:700' ] || fail "expected owner 0 and mode 0700 on $directory"
    bytes=$(stat -Lc '%s' "$source")
    mount -t tmpfs -o "size=$((bytes+65536)),mode=0700,nosuid,nodev,exec,noswap" sim-platform-k3s-code "$directory" ||
        fail "cannot mount noswap tmpfs at $directory"
    cp "$source" "$directory/k3s" || fail "cannot copy $source to $directory/k3s"
    chmod 0555 "$directory/k3s"
    cmp "$source" "$directory/k3s" || fail "copied bytes in $directory/k3s differ from $source"
    mount -t tmpfs -o remount,ro,nosuid,nodev,exec,noswap sim-platform-k3s-code "$directory" ||
        fail "cannot remount noswap tmpfs read-only at $directory"
    mount -o bind "$directory/k3s" "$target" || fail "cannot bind $directory/k3s to $target"
    verify "$directory" "$target"
}

case "${1:-apply}" in
    apply)
        if [ ! -e "$pages" ]; then mkdir -m 0700 "$pages"; fi
        prepare "$binary" "$pages" "$binary"
        ;;
    check) verify "$pages" "$binary" ;;
    self-test)
        temp=
        cleanup() {
            trap '' HUP INT TERM QUIT PIPE
            [ -n "$temp" ] || return 0
            if mounted "$temp/bin/k3s"; then umount "$temp/bin/k3s"; fi
            if mounted "$temp/pages"; then umount "$temp/pages"; fi
            rm -f "$temp/bin/k3s"
            for dir in "$temp/pages" "$temp/bin" "$temp"; do
                if [ -d "$dir" ]; then rmdir "$dir"; fi
            done
        }
        trap cleanup EXIT
        trap 'exit 129' HUP
        trap 'exit 130' INT
        trap 'exit 143' TERM
        trap 'exit 131' QUIT
        trap 'exit 141' PIPE
        temp=$(mktemp -d /run/sim-k3s-mapping-check.XXXXXX)
        mkdir -m 0700 "$temp/pages" "$temp/bin"
        touch "$temp/bin/k3s"
        before=$(stat -Lc '%d:%i' "$binary")
        prepare "$binary" "$temp/pages" "$temp/bin/k3s"
        prepare "$binary" "$temp/pages" "$temp/bin/k3s"
        "$temp/bin/k3s" --version
        sha256sum "$temp/bin/k3s"
        awk -v a="$temp/pages" -v b="$temp/bin/k3s" '$5 == a || $5 == b' /proc/self/mountinfo
        [ "$(stat -Lc '%d:%i' "$binary")" = "$before" ] || fail "self-test changed the inode of $binary"
        ;;
    *) exit 2 ;;
esac
