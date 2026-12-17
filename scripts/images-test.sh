#!/usr/bin/env bash
# Checks the netd image without granting it anything:
#   1. its unit tests, built with the image's C library (musl);
#   2. the final image runs as uid 10001, and its binary carries exactly the four
#      file capabilities (an xattr: lost if set in another stage and COPY'd);
#   3. without them in the bounding set, the kernel refuses to start it, rather
#      than letting it run half-privileged.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
tag="ranlab-netd-check:$$"
trap 'docker image rm -f "$tag" >/dev/null 2>&1 || true' EXIT

docker build -q -f "$root/docker/netd.Dockerfile" --target test "$root" >/dev/null
echo "  ok  netd unit tests pass on musl"
docker build -q -f "$root/docker/netd.Dockerfile" -t "$tag" "$root" >/dev/null

uid=$(docker run --rm --network none --entrypoint id "$tag" -u)
[ "$uid" = 10001 ] || { echo "netd image runs as uid $uid, not 10001" >&2; exit 1; }
echo "  ok  runs as uid 10001"

caps=$(docker run --rm --network none --entrypoint getcap "$tag" /usr/local/bin/ranlab-netd)
want="/usr/local/bin/ranlab-netd cap_net_admin,cap_net_raw,cap_sys_ptrace,cap_sys_admin=ep"
[ "$caps" = "$want" ] || { echo "file capabilities: got '$caps', want '$want'" >&2; exit 1; }
echo "  ok  file capabilities: ${caps#* }"

if out=$(docker run --rm --network none "$tag" --version 2>&1); then
    echo "netd started without its capabilities in the bounding set: $out" >&2
    exit 1
fi
case $out in
*"operation not permitted"*) echo "  ok  refuses to start without cap_add (EPERM)" ;;
*) echo "unexpected failure without cap_add: $out" >&2; exit 1 ;;
esac
