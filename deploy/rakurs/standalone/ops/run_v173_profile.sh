#!/usr/bin/env bash
# Run a pinned main audit without changing the installed release or local branch.
set -Eeuo pipefail
umask 077
sha=${1:?Expected full main SHA}
cycle=${2:-}
args=(--latest-only)
module=standalone.ops.audit_v173_profile
input=/dev/null
if [[ $cycle == --outside ]]; then
    input=${3:?Expected completed latest-only report}
    [[ -f $input && -r $input && -s $input ]]
    module=standalone.ops.replay_v173_outside
    args=()
elif [[ -n $cycle ]]; then
    [[ $cycle =~ ^v100p_[0-9a-f]{32}_04$ ]]
    args=(--archive "$cycle")
fi
[[ $sha =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse origin/main)" = "$sha"
report=$(mktemp "$HOME/RAKURS-V173-PROFILE-$(date +%Y%m%d-%H%M%S)-XXXXXXXX.log")
work=$(mktemp -d /tmp/rakurs-v173.XXXXXXXX)
finish() {
    local rc=$?
    rm -rf -- "$work"
    echo "REPORT=$report"
    echo "EXIT_STATUS=$rc"
}
trap finish EXIT
git archive "$sha" deploy/rakurs | tar -x -C "$work"
chmod 755 "$work"
chmod -R a+rX "$work/deploy"
sudo -u rakurs env \
    PYTHONPATH="$work/deploy/rakurs" \
    RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
    RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
    RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
    timeout 60s /var/lib/rakurs/.venv/bin/python -P -B -u \
    -m "$module" --sha "$sha" "${args[@]}" \
    < "$input" 2>&1 | tee "$report" | awk '!/^(PROFILE_FIELD|REPLAY_FIELD) / {print; fflush()}'
if [[ $cycle == --outside ]]; then
    echo "REPLAY_TOTAL=$(grep -Ec '^(REPLAY_FIELD|REPLAY_ISSUE) ' "$report")"
    exit 0
fi
echo "INVENTORY_TOTAL=$(grep -c '^PROFILE_FIELD ' "$report")"
