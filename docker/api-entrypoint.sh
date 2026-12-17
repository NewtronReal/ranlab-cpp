#!/bin/sh
# Prepares ranlab-api's state directory, then runs `ranlab "$@"`.
#
# The state directory must be at the SAME path on the host and in this container
# (compose.yaml mounts it so). The API asks Docker to bind-mount two things into
# every node's container: the node's agent socket directory and ranlab-init. Docker
# resolves bind-mount sources on the host, not in here, so a path that only exists
# inside this container would mount nothing (or an empty directory).
set -eu

state=${RANLAB_STATE_DIR:-/var/lib/ranlab}
case $state in
/*) ;;
*) echo "ranlab: RANLAB_STATE_DIR must be an absolute path, got '$state'" >&2; exit 2 ;;
esac
mkdir -p "$state/agents" "$state/bin"

# ranlab-init goes where node containers can mount it from. RANLAB_INIT_BINARY=off
# turns it off (a fabric that never creates the interfaces it would wait for).
if [ "${RANLAB_INIT_BINARY:-}" != off ]; then
    install -m 0755 /opt/ranlab/ranlab-init "$state/bin/ranlab-init"
    export RANLAB_INIT_BINARY="$state/bin/ranlab-init"
fi
export RANLAB_DB="${RANLAB_DB:-$state/ranlab.db}"
export RANLAB_AGENT_DIR="${RANLAB_AGENT_DIR:-$state/agents}"
exec ranlab "$@"
