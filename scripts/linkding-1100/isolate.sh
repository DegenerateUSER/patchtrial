#!/bin/sh
# Enter a fresh rootless network namespace for a reviewed local phase.
set -eu
umask 077
root=/home/patchtrialqa/arm64-acceptance/linkding-1100-clean.hrBKOP
ram=/dev/shm/patchtrial-linkding-1100.N1yA7l
[ "$#" -ge 1 ]
[ "$(id -u)" != 0 ] && [ "$(uname -sm)" = 'Linux aarch64' ]
[ "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs ]
outer_ns=$(readlink /proc/self/ns/net)
work=$(mktemp -d "$ram/run-1100.XXXXXXXX")
mkdir "$work/home" "$work/tmp"
trap 'rm -rf -- "$work"' EXIT
runner="$root/patchtrial/scripts/linkding-1100/runner.py"
/usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C TZ=UTC CI=1 NO_COLOR=1 \
  SYNAPSE_TELEMETRY=0 HOME="$work/home" TMPDIR="$work/tmp" \
  /usr/bin/unshare --user --map-root-user --net --fork --kill-child /bin/sh -eu -c '
    outer=$1; root=$2; ram=$3; work=$4; runner=$5; shift 5
    [ "$(readlink /proc/self/ns/net)" != "$outer" ]
    ip link set dev lo up
    [ "$(ip -o link show | wc -l)" -eq 1 ]
    [ -z "$(ip -4 route show default)" ] && [ -z "$(ip -6 route show default)" ]
    exec "$ram/mcp-python/bin/python" -E -s -B "$runner" "$root" "$ram" "$work" "$outer" "$@"
  ' sh "$outer_ns" "$root" "$ram" "$work" "$runner" "$@"
