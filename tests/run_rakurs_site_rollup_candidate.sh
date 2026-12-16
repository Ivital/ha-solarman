#!/usr/bin/env bash
# Pinned, check-only candidate acceptance; no deployment and no SQL writes.
set -Eeuo pipefail
umask 077
REV=${1:?candidate SHA}
[[ "$REV" =~ ^[a-f0-9]{40}$ && "$REV" == "$(git rev-parse FETCH_HEAD)" ]]
sudo -v
WORK=$(sudo -n mktemp -d /run/rakurs-rollup-candidate.XXXXXXXX)
trap 'sudo -n rm -rf -- "$WORK"' EXIT
# Retain deployed worker dependencies; isolate the candidate source tree.
git archive "$REV" deploy/rakurs | sudo -n tar -x -C "$WORK"
sudo -n chmod -R a+rX "$WORK"
sudo -n chmod 755 "$WORK"
echo "CANDIDATE=$REV MODE=check-only"
FAILED=0
for DAY in 2026-12-{06..09}; do
    echo "=== SITE ROLLUP CANDIDATE $DAY ==="
    if sudo -n systemd-run --quiet --wait --pipe --collect \
        --uid=rakurs-rollup --working-directory="$WORK" \
        -p UMask=0077 -p NoNewPrivileges=yes -p ProtectSystem=strict \
        -p PrivateTmp=yes -p RuntimeMaxSec=90 \
        --setenv="PYTHONPATH=$WORK/deploy/rakurs:/opt/rakurs-rollup/packages" \
        /usr/bin/python3 -B -S -m standalone.site_rollup_refresh \
        --from "$DAY" --through "$DAY"; then
        echo "CANDIDATE_DAY=$DAY PASS"
    else
        echo "CANDIDATE_DAY=$DAY FAIL"
        FAILED=$((FAILED+1))
    fi
done
echo "FAILED_DAYS=$FAILED"
echo "ARCHIVE_WRITES=0 DERIVED_WRITES=0 DEPLOYED=NO"
test "$FAILED" -eq 0
echo CANDIDATE_ROLLUP_CHECK=PASS
