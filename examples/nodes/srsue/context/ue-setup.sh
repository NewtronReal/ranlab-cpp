#!/bin/sh
# srsUE creates its tunnel itself, but needs /dev/net/tun: Docker allows the
# device and the MKNOD capability, yet does not always create the node.
set -eu
[ -c /dev/net/tun ] || { mkdir -p /dev/net && mknod /dev/net/tun c 10 200; }
echo "/dev/net/tun ready"
