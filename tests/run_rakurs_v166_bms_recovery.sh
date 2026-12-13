#!/usr/bin/env bash
# PR 207: retrieve only sanitized service error codes, no replay of daily diagnostics.
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
sha=${1:?main commit}
release=${2:?release gate}
infra=${3:?infrastructure}
browser="$HOME/.venvs/rakurs-browser/bin/python"
test -x "$browser"
test "$(git rev-parse origin/main)" = "$sha"
git show "$sha:deploy/rakurs/standalone/ops/deploy_v166_web_main.sh" |
    bash -s -- "$sha" "$release" "$infra"
test "$(git rev-parse HEAD)" = "$sha"
systemctl is-active rakurs-{standalone,poller,decoder}.service nginx.service rakurs-alert-monitor.timer
report=$(mktemp "$HOME/RAKURS-V166-BMS-RECOVERY-$(date +%Y%m%d-%H%M%S)-XXXXXXXX.log")
tmp=$(mktemp -d /tmp/rakurs-peaks.XXXXXXXX)
trap 'rc=$?; rm -rf -- "$tmp"; echo "REPORT=$report"; echo "EXIT_STATUS=$rc"' EXIT
git archive "$sha" deploy/rakurs tests/manual_rakurs_v166_mppt_peaks.py | tar -x -C "$tmp"
chmod -R a+rX "$tmp"
sudo -v
echo "SOURCE_SHA=$sha" | tee "$report"
codes(){
    sudo -n journalctl -q -u rakurs-standalone.service --no-pager -o cat --since "$1" --until "$2" |
        python3 -I -B -c 'import collections,json,re,sys
codes=collections.Counter()
for line in sys.stdin:
    m=re.search(r"Database failure: type=([A-Za-z0-9_]+) mysql_errno=(None|[0-9]+) endpoint=bms_cells\b",line)
    if m: codes["/".join(m.groups())]+=1
print("BMS_SERVICE",sys.argv[1],json.dumps(codes))' "$3"
}
result=0
{
    codes "2026-12-13 16:19:00 UTC" "2026-12-13 16:22:00 UTC" previous || echo "JOURNAL_PREVIOUS=UNAVAILABLE"
    if sudo -n -u rakurs env PYTHONPATH="$tmp/deploy/rakurs" RAKURS_MYSQL_REQUIRE_TLS=1 \
        RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web \
        RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
        timeout -k 2s 45s /var/lib/rakurs/.venv/bin/python -P -B -u \
        "$tmp/tests/manual_rakurs_v166_mppt_peaks.py" </dev/null; then
        echo "MPPT_PEAKS=PASS"
    else
        echo "MPPT_PEAKS=REVIEW"
    fi
} 2>&1 | tee -a "$report"
grep -qx 'MPPT_PEAKS=PASS' "$report" || result=2
start=$(date +%s)
if ! "$browser" -B -u tests/manual_rakurs_v166_bms_groups.py --bms-only </dev/tty 2>&1 | tee -a "$report"; then
    result=2
    { codes "@$start" now current || echo "JOURNAL_CURRENT=UNAVAILABLE"; } | tee -a "$report"
fi
if [[ $result == 0 ]]; then
    echo "RAKURS_V166_BMS_RECOVERY=PASS G7=OPEN" | tee -a "$report"
else
    echo "RAKURS_V166_BMS_RECOVERY=REVIEW G7=OPEN" | tee -a "$report"
    exit 2
fi
