#!/usr/bin/env bash
# One web release plus targeted, read-only checks. Keep the CSV private to the operator.
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
sha=${1:?main commit}
release=${2:?release run}
infra=${3:?infrastructure run}
source_csv=${4:?original wire day CSV}
test -s "$source_csv"
test "$(git rev-parse origin/main)" = "$sha"
git show "$sha:deploy/rakurs/standalone/ops/deploy_v166_web_main.sh" |
    bash -s -- "$sha" "$release" "$infra"
test "$(git rev-parse HEAD)" = "$sha"
log=$(mktemp "$HOME/RAKURS-V166-PAIR-$(date +%Y%m%d-%H%M%S)-XXXXXXXX.log")
work=$(mktemp -d /tmp/rakurs-pair.XXXXXXXX)
finish() {
    local rc=$?
    rm -rf -- "$work"
    echo "REPORT=$log"
    echo "EXIT_STATUS=$rc"
}
trap finish EXIT
git show "$sha:tests/manual_rakurs_v166_pair_integrity.py" > "$work/check.py"
chmod 755 "$work"
chmod 644 "$work/check.py"
{
    echo "SOURCE_SHA=$sha"
    sha256sum "$source_csv"
    systemctl is-active rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service rakurs-alert-monitor.timer
    for file in archive_integrity.py paired_history.py paired_snapshot.py; do
        git show "$sha:deploy/rakurs/standalone/$file" | sudo -u rakurs cmp - "/opt/rakurs/standalone/$file"
    done
    sudo -u rakurs env RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
        RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
        RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret PYTHONPATH=/opt/rakurs \
        timeout -k 3s 40s /var/lib/rakurs/.venv/bin/python -P -B -u "$work/check.py" < "$source_csv"
} 2>&1 | tee "$log"
echo "RAKURS_V166_PAIR_INTEGRITY=PASS G7=OPEN"
