#!/usr/bin/env bash
# Builds the base images the 5G example packages are FROM, from pinned upstream
# source (examples/images/*/Dockerfile). Run once; takes an hour or more the
# first time (OCUDU is large), seconds after that (Docker's build cache).
#
#   scripts/ran-images.sh [ocudu|open5gs|srsue ...]   (default: all three)
#   JOBS=4 scripts/ran-images.sh                      parallel compile jobs (default 2;
#                                                     each C++ job can take 1-2 GiB)
#
# The images are for this machine: OCUDU compiles with -mcpu/-march=native.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
jobs=${JOBS:-2}
declare -A tag=(
  [ocudu]=ranlab-ex/ocudu-gnb:26.10
  [open5gs]=ranlab-ex/open5gs:2.7.6
  [srsue]=ranlab-ex/srsue:23.11
)
targets=("$@")
[ ${#targets[@]} -gt 0 ] || targets=(open5gs srsue ocudu)
for t in "${targets[@]}"; do
  [ -n "${tag[$t]:-}" ] || { echo "unknown image $t (ocudu, open5gs, srsue)" >&2; exit 2; }
done
# One at a time: three C++ builds at once would run a laptop out of memory.
for t in "${targets[@]}"; do
  echo "== ${tag[$t]} (JOBS=$jobs)"
  start=$SECONDS
  DOCKER_BUILDKIT=1 docker build --build-arg JOBS="$jobs" -t "${tag[$t]}" "$root/examples/images/$t"
  echo "== ${tag[$t]} built in $(( (SECONDS - start) / 60 )) min"
done
