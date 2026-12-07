#!/bin/sh
# Execute the three curated fixtures and verify the resulting records offline.
set -eu
umask 077
if [ "$#" -ne 7 ] || [ "$7" != '--accept-fixed-fixtures' ]; then
    echo 'Usage: run-linux.sh CASE TOOLS BASE FIX APP_TOOL NEW_EVIDENCE --accept-fixed-fixtures' >&2
    exit 2
fi
case_id=$1
tools=$(realpath "$2")
base=$(realpath "$3")
fix=$(realpath "$4")
app_tool=$(realpath -s "$5")
evidence=$(realpath -m "$6")
[ "$(uname -sm)" = 'Linux aarch64' ] && [ "$(id -u)" != 0 ]
[ ! -e "$6" ] && [ ! -L "$6" ] && [ -x "$app_tool" ]
mkdir -- "$evidence"
script=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)/runner.py
outer=$(readlink /proc/self/ns/net)
runtime=$(mktemp -d "${TMPDIR:-/tmp}/patchtrial-coverage.XXXXXXXX")
trap 'rm -rf -- "$runtime"' EXIT
phase() {
    key=$1
    kind=$2
    shift 2
    work="$runtime/$key"
    mkdir "$work"
    unshare --user --map-root-user --net --fork --kill-child -- sh -ec '
        live=$(readlink /proc/self/ns/net)
        test "$live" != "$1"; shift
        ip link set lo up
        test "$(ip -o link show | wc -l)" -eq 1
        test -z "$(ip -4 route show default)" && test -z "$(ip -6 route show default)"
        exec "$@"
    ' coverage "$outer" "$tools/mcp-python/bin/python" -E -s -B "$script" "$kind" "$case_id" \
       --outer "$outer" --evidence "$evidence" --work "$work" --tools "$tools" \
       --base "$base" --fix "$fix" --app-tool "$app_tool" "$@"
}
phase initial review > "$evidence/review.log" 2>&1 || { cat "$evidence/review.log" >&2; exit 1; }
for mode in fix noop stale; do
    approved=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["review_sha256"])' "$evidence/$mode-proposal.json")
    printf '%s approved SHA-256 %s\n' "$mode" "$approved"
    phase "$mode-run" run --mode "$mode" --approved "$approved" > "$evidence/$mode-run.log" 2>&1 || { cat "$evidence/$mode-run.log" >&2; exit 1; }
    checksum=$(sha256sum "$evidence/$mode-receipt.json" | cut -d ' ' -f 1)
    phase "$mode-verify" verify --mode "$mode" --checksum "$checksum" > "$evidence/$mode-offline.json" 2>&1 || { cat "$evidence/$mode-offline.json" >&2; exit 1; }
    cmp "$evidence/$mode-run.log" "$evidence/$mode-offline.json"
    printf '%s  %s-receipt.json\n' "$checksum" "$mode" >> "$evidence/SHA256SUMS"
    cat "$evidence/$mode-offline.json"
done
