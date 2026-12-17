#!/usr/bin/env bash
# check-dco.sh: fail if any commit in a range lacks a Signed-off-by line
# matching its author (Developer Certificate of Origin, see CONTRIBUTING.md).
#
# Usage: scripts/check-dco.sh BASE..HEAD
set -euo pipefail
range=${1:?usage: check-dco.sh BASE..HEAD}
bad=0
while read -r sha; do
	author=$(git log -1 --format='%an <%ae>' "$sha")
	if ! git log -1 --format='%(trailers:key=Signed-off-by,valueonly)' "$sha" | grep -qxF "$author"; then
		echo "missing 'Signed-off-by: $author' on $(git log -1 --format='%h %s' "$sha")"
		bad=1
	fi
done < <(git rev-list --no-merges "$range")
if ((bad)); then
	echo "Fix with: git rebase --signoff $range"
	exit 1
fi
echo "DCO: every commit in $range is signed off"
