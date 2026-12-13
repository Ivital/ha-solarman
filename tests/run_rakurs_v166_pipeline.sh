#!/usr/bin/env bash
# One staging-free operator read. Leave installed files, monitor state and Git HEAD untouched.
set -Eeuo pipefail
umask 077
sha=${1:?Expected main SHA}
base=04e4ff81ddc1dfe47369760af015ab0aae2fd178
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse origin/main)" = "$sha"
test "$(git rev-parse HEAD)" = "$base"
git merge-base --is-ancestor "$base" "$sha"
prefix=deploy/rakurs/standalone
git diff --quiet "$base" "$sha" -- "$prefix/app.py"
report=$(mktemp "$HOME/RAKURS-V166-PIPELINE-$(date +%Y%m%d-%H%M%S)-XXXXXXXX.log")
work=$(mktemp -d /tmp/rakurs-pipeline.XXXXXXXX)
finish() {
    local rc=$?
    rm -rf -- "$work"
    echo "REPORT=$report"
    echo "EXIT_STATUS=$rc"
}
trap finish EXIT
git archive "$sha" "$prefix/alert_monitor.py" tests/manual_rakurs_v166_pipeline.py \
    tests/manual_rakurs_v173_{controls,derived,pv_screen}.py | tar -x -C "$work"
chmod -R a+rX "$work"
sudo -v
{
    echo "CANDIDATE=$sha BASE=$base"
    git show "$base:$prefix/app.py" | sudo -u rakurs cmp - /opt/rakurs/standalone/app.py || exit 2
    echo INSTALLED_APP_MATCH=YES
    for service in rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service rakurs-alert-monitor.timer; do
        echo "$service=$(systemctl is-active "$service" || true)"
    done
    sudo -u rakurs env RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
        RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
        RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
        timeout -k 3s 65s /var/lib/rakurs/.venv/bin/python -I -B -u "$work/tests/manual_rakurs_v166_pipeline.py"
} 2>&1 | tee "$report"
