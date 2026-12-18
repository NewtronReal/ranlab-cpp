#!/bin/bash
# Runs the Open5GS 5G daemons on one config and stops them all when one exits,
# so the node fails as a whole (and ran_node.py reports it) instead of limping on.
set -u
cfg=$1
pids=()
for nf in nrf scp ausf udm udr pcf nssf bsf smf upf amf; do  # NRF first: the others register with it
  "open5gs-${nf}d" -c "$cfg" &
  pids+=($!)
  [ "$nf" = scp ] && sleep 1
done
trap 'kill "${pids[@]}" 2>/dev/null' TERM INT
wait -n "${pids[@]}"
code=$?
echo "error: an Open5GS daemon exited with $code; stopping the core"
kill "${pids[@]}" 2>/dev/null
wait
exit "$code"
