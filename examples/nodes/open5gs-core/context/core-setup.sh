#!/bin/sh
# Prepares the core before its daemons start: MongoDB with the one subscriber the
# lab's UE uses, and the UPF's tunnel interface (the UEs' gateway).
#   core-setup.sh IMSI K OPC APN UE_GATEWAY/PREFIX
set -eu
imsi=$1 k=$2 opc=$3 apn=$4 gw=$5

mkdir -p /var/lib/ran-mongo
mongod --dbpath /var/lib/ran-mongo --bind_ip 127.0.0.1 --fork --logpath /var/log/mongod.log --quiet
i=0
until mongosh --quiet --eval 'db.runCommand({ ping: 1 }).ok' >/dev/null 2>&1; do
  i=$((i + 1)); [ "$i" -lt 60 ] || { echo "error: MongoDB did not start"; exit 1; }
  sleep 1
done
# remove first: a restarted container keeps its database
open5gs-dbctl remove "$imsi" >/dev/null
open5gs-dbctl add_ue_with_apn "$imsi" "$k" "$opc" "$apn" >/dev/null
echo "subscriber $imsi added (apn $apn)"

# The UPF sends UE traffic into ogstun. Docker allows /dev/net/tun but may not create it.
[ -c /dev/net/tun ] || { mkdir -p /dev/net && mknod /dev/net/tun c 10 200; }
ip link show ogstun >/dev/null 2>&1 || ip tuntap add name ogstun mode tun
ip addr replace "$gw" dev ogstun
ip link set ogstun up
echo "ogstun up with $gw"
