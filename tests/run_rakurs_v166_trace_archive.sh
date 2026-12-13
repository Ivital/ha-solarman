#!/usr/bin/env bash
# Resume only the interrupted MySQL window from the operator report for PR 204.
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
sha=${1:?main SHA}
base=8c6ed3b7ba2e5dd3f8e0de9de90e850f00794f5d
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse origin/main)" = "$sha"
test "$(git rev-parse HEAD)" = "$base"
git merge-base --is-ancestor "$base" "$sha"
git diff --quiet "$base" "$sha" -- deploy/rakurs
report=$(mktemp "$HOME/RAKURS-V166-ARCHIVE-$(date +%Y%m%d-%H%M%S)-XXXXXXXX.log")
state="$HOME/RAKURS-V166-ARCHIVE-$sha.checkpoint"
[[ ! -L "$state" && ( ! -e "$state" || ( -f "$state" && -O "$state" ) ) ]]
tmp=$(mktemp -d /tmp/rakurs-archive.XXXXXXXX)
finish(){
    local rc=$?
    rm -rf -- "$tmp"
    if [[ $rc != 0 ]]; then
        echo "RAKURS_V166_ARCHIVE=REVIEW G7=OPEN" | tee -a "$report"
    fi
    if [[ -s "$state" ]]; then echo "CHECKPOINT=$state"; fi
    echo "REPORT=$report"
    echo "EXIT_STATUS=$rc"
}
trap finish EXIT
git archive "$sha" deploy/rakurs tests/manual_rakurs_v166_trace.py | tar -x -C "$tmp"
chmod -R a+rX "$tmp"
sudo -v
echo "ARCHIVE_ONLY=$sha INSTALLED_BASE=$base" | tee "$report"
sudo -n -u rakurs env PYTHONPATH="$tmp/deploy/rakurs" \
    RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
    RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
    RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
    timeout -k 2s 165s /var/lib/rakurs/.venv/bin/python -P -B -u \
    "$tmp/tests/manual_rakurs_v166_trace.py" --resume-204 "$sha" <> "$state" 2>&1 | tee -a "$report"
echo "RAKURS_V166_ARCHIVE=PASS G7=OPEN" | tee -a "$report"
