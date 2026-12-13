#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
sha=${1:?main SHA}
release=${2:?release run}
infra=${3:?infrastructure run}
browser="$HOME/.venvs/rakurs-browser/bin/python"
test -x "$browser"
test "$(git rev-parse origin/main)" = "$sha"
test "$(git rev-parse HEAD)" = 10809cb2037cd4a9498f40da3456f16605938d7d
git show "$sha:deploy/rakurs/standalone/ops/deploy_v166_web_main.sh" |
    bash -s -- "$sha" "$release" "$infra"
test "$(git rev-parse HEAD)" = "$sha"
systemctl is-active rakurs-{standalone,poller,decoder}.service nginx.service rakurs-alert-monitor.timer
report=$(mktemp "$HOME/RAKURS-V166-TRACE-$(date +%Y%m%d-%H%M%S)-XXXXXXXX.log")
tmp=$(mktemp -d /tmp/rakurs-trace.XXXXXXXX)
private=$(mktemp -d /tmp/rakurs-evidence.XXXXXXXX)
trap 'rc=$?; rm -rf -- "$tmp" "$private"; echo "REPORT=$report"; echo "EXIT_STATUS=$rc"' EXIT
git archive "$sha" deploy/rakurs tests/manual_rakurs_v166_trace.py tests/manual_rakurs_v173_derived.py | tar -x -C "$tmp"
chmod -R a+rX "$tmp"
script="$tmp/tests/manual_rakurs_v166_trace.py"
database_check(){
    sudo -n -u rakurs env PYTHONPATH="$tmp/deploy/rakurs" RAKURS_MYSQL_REQUIRE_TLS=1 \
        RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web \
        RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
        timeout -k 2s 58s /var/lib/rakurs/.venv/bin/python -P -B -u "$script" "$1"
}
sudo -v
{
    echo "SOURCE_SHA=$sha"
    systemctl show rakurs-poller.service --property=Environment --value |
        python3 -I -B -c 'import sys,shlex
flags=dict(v.split("=",1) for v in shlex.split(sys.stdin.read()) if "=" in v)
for k in ("PERSISTENT_RTU_APPROVED","FULL_REGISTER_SCAN_APPROVED","RAW_GROUP_CAPTURE_APPROVED"):
    x=flags.get("RAKURS_"+k)
    print("UNIT_"+k+"="+(x if x in ("YES","NO") else "UNKNOWN"))'
    for file in persistent_rtu.py full_register_scan.py poll_worker.py; do
        if sudo -n -u rakurs-poller cmp -s "$tmp/deploy/rakurs/standalone/$file" "/opt/rakurs-poller/standalone/$file"; then
            echo "POLLER_MATCH=$file"
        else
            echo "POLLER_UNCONFIRMED=$file"
        fi
    done
} | tee "$report"
result=0
"$browser" -B -u "$script" --browser "$private/trace.json" </dev/tty 2>&1 | tee -a "$report" || result=2
sudo -v
if [[ -s "$private/trace.json" ]]; then
    database_check --replay < "$private/trace.json" 2>&1 | tee -a "$report" || result=2
else
    result=2
fi
database_check --archive </dev/null 2>&1 | tee -a "$report" || result=2
if [[ $result == 0 ]]; then
    echo "RAKURS_V166_TRACE=PASS G7=OPEN" | tee -a "$report"
else
    echo "RAKURS_V166_TRACE=REVIEW G7=OPEN" | tee -a "$report"
    exit 2
fi
