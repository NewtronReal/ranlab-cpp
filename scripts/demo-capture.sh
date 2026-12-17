#!/usr/bin/env bash
# Makes docs/media/demo.gif: the fh-smoke demo lab in the UI, one frame per view.
#
# Runs the shipped images with the dry fabric (compose.dry.yaml: no root), uploads
# the demo packages, deploys fh-smoke, screenshots each page with headless
# Chromium, and joins the frames with ffmpeg. Everything it starts is removed
# afterwards, also on failure. Needs: docker compose, chromium-browser, ffmpeg.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
work="$root/build/demo-capture"
out="$root/docs/media/demo.gif"
port=${RANLAB_DEMO_PORT:-18090}
api="http://127.0.0.1:$port"
lab=fh-smoke
rm -rf "$work" && mkdir -p "$work/state" "$work/frames" "$(dirname "$out")"
export RANLAB_REGISTRY=ranlab-demo RANLAB_VERSION=capture RANLAB_STATE_DIR="$work/state" \
    RANLAB_PORT="$port"
compose() { docker compose -p ranlab-demo -f "$root/compose.yaml" -f "$root/compose.dry.yaml" "$@"; }

cleanup() {
    local status=$?
    docker ps -aq --filter "label=io.ranlab.lab=$lab" | xargs -r docker rm -f >/dev/null
    docker network ls -q --filter "label=io.ranlab.lab=$lab" | xargs -r docker network rm >/dev/null
    compose down -v --remove-orphans >/dev/null 2>&1 || true
    docker image rm -f "ranlab-demo/ranlab-api:capture" >/dev/null 2>&1 || true
    docker run --rm --security-opt label=disable -v "$work:/w" alpine:3.20 rm -rf /w/state \
        >/dev/null 2>&1 || true
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT

echo "starting the stack..."
compose up -d --build --wait --wait-timeout 120 >/dev/null
post() { curl -fsS -m "$3" -X POST -H "Content-Type: $2" --data-binary "@$1" "$4" >/dev/null; }
for p in dummy-oru dummy-odu ptp-gm; do
    "$root/.venv/bin/ranlab" pkg build -o "$work/$p.rlpkg" "$root/examples/nodes/$p" >/dev/null
    post "$work/$p.rlpkg" application/zip 60 "$api/api/v1/packages"
done
post "$root/examples/labs/fh-smoke.json" application/json 30 "$api/api/v1/labs"
echo "deploying $lab (builds the package images the first time)..."
curl -fsS -m 900 -X POST "$api/api/v1/labs/$lab/deploy" >/dev/null
sleep 10 # stages advance, the O-DU locks to the grandmaster, counters grow

shot() { # name, hash route
    chromium-browser --headless=new --disable-gpu --hide-scrollbars --no-first-run \
        --user-data-dir="$work/chrome" --window-size=1280,860 --virtual-time-budget=6000 \
        --screenshot="$work/frames/$1.png" "$api/#$2" >/dev/null 2>&1
    echo "  frame $1"
}
shot 1-labs "/"
shot 2-topology "/labs/$lab"
shot 3-gm "/labs/$lab/nodes/gm"
shot 4-du "/labs/$lab/nodes/du1"
shot 5-traffic "/labs/$lab/traffic"
shot 6-packages "/packages"

# One frame every 2.5 s; a palette made from the frames keeps text sharp.
ffmpeg -loglevel error -y -framerate 0.4 -pattern_type glob -i "$work/frames/*.png" \
    -vf "scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=none" \
    -loop 0 "$out"
rm -rf "$root/build/demo-frames" && cp -r "$work/frames" "$root/build/demo-frames" # for review
echo "wrote $out ($(du -h "$out" | cut -f1)); frames in build/demo-frames"
