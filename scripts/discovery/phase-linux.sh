#!/bin/sh
# Run one reviewed discovery phase with fresh private loopback only.
set -eu
umask 077
[ "$#" -ge 4 ] || { echo 'Usage: phase-linux.sh TOOLS NEW_PHASE_DIR review|run ...' >&2; exit 2; }
[ "$(uname -sm)" = 'Linux aarch64' ] && [ "$(id -u)" != 0 ]
tools=$(realpath "$1")
phase=$(realpath -m "$2")
kind=$3
shift 3
case "$kind" in review|run) ;; *) exit 2;; esac
mkdir -m 700 -- "$phase"
mkdir -m 700 -- "$phase/env"
script=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)/runner.py
outer=$(readlink /proc/self/ns/net)
exec /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME="$phase/env" TMPDIR="$phase/env" LC_ALL=C TZ=UTC \
  /usr/bin/unshare --user --map-root-user --net --fork --kill-child -- /bin/sh -eu -c '
    ip link set dev lo up
    exec "$@"
  ' sh "$tools/mcp-python/bin/python" -E -s -B "$script" "$kind" \
  --tools "$tools" --work "$phase/work" --outer "$outer" "$@"
