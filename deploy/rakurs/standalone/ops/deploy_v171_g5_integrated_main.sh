#!/usr/bin/env bash
# One integrated V171 web deployment, exact green main, no schema or poller changes.
set -Eeuo pipefail
umask 077
BASE=c83c185307fd5388e3f68bcc3c9ce2a2dc5847be
EXPECTED=${1:?SHA} RELEASE_RUN=${2:?release CI} INFRA_RUN=${3:?infra CI}
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ && "$RELEASE_RUN" =~ ^[0-9]+$ && "$INFRA_RUN" =~ ^[0-9]+$ && "$RELEASE_RUN" != "$INFRA_RUN" ]]
cd "$HOME/deye-monitoring-src"
P=deploy/rakurs/standalone
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
case "$(git rev-parse HEAD)" in "$BASE"|"$EXPECTED") ;; *) exit 1;; esac
git merge-base --is-ancestor "$BASE" "$EXPECTED"
while read -r f; do
 case "$f" in
 "$P/app.py"|"$P/history_cache.py"|"$P/site_history.py"|"$P/site_rollup.py"|"$P/site_rollup_store.py"|"$P/site_history_materialized.py"|"$P/ops/deploy_v171_g5_integrated_main.sh"|"$P/V171_G5_INTEGRATED.md"|tests/test_rakurs_v171_g5_integrated.py) ;;
 *) echo "OUT_OF_SCOPE=$f"; exit 1;;
 esac
done < <(git diff --name-only "$BASE" "$EXPECTED")
for RUN in "$RELEASE_RUN" "$INFRA_RUN"; do
 if [[ "$RUN" == "$RELEASE_RUN" ]]; then NAME="RAKURS release gate"; else NAME="RAKURS infrastructure and protocol"; fi
 RESULT=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
 test "$RESULT" = "$NAME|$EXPECTED|main|push|completed|success"
done
echo CI_GATE=PASS
sudo -v
git merge --ff-only "$EXPECTED"
sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- "$PWD" "$(id -un)" "$BASE" "$EXPECTED" <<'ROOT'
set -Eeuo pipefail
umask 077
REPO=$1 OPERATOR=$2 BASE=$3 EXPECTED=$4
P=deploy/rakurs/standalone
LIVE=/opt/rakurs/standalone
UNIT=rakurs-standalone.service
CACHE_TIMER=rakurs-history-cache.timer
CACHE_UNIT=rakurs-history-cache.service
DOMAIN=rakurs.zakryttya.org.ua
FILES=(app.py history_cache.py site_history.py site_rollup.py site_rollup_store.py site_history_materialized.py)
WORK=$(mktemp -d /opt/.rakurs-g5-integrated.XXXXXXXX)
BACKUP=$(mktemp -d /var/backups/rakurs-g5-integrated.XXXXXXXX)
ARMED=0 COMMITTED=0 TIMER_STOPPED=0
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
identity(){ systemctl show rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
http(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){ local code; for i in {1..12}; do code=$(http || true); if [[ "$code" == "$HTTP_BASE" ]] && systemctl is-active --quiet "$UNIT"; then return 0; fi; sleep 1; done; return 1; }
finish(){
 local rc=$?
 trap - EXIT
 set +e
 if (( ARMED && ! COMMITTED )); then
   systemctl stop "$UNIT"
   for f in "${FILES[@]}"; do cp -p "$BACKUP/$f" "$LIVE/.$f.rollback" && mv -fT "$LIVE/.$f.rollback" "$LIVE/$f" || rc=1; done
   systemctl start "$UNIT" && ready && echo G5_ROLLBACK_HTTP=PASS || { echo G5_ROLLBACK_HTTP=FAIL; rc=1; }
 fi
 if (( TIMER_STOPPED )); then systemctl start "$CACHE_TIMER" || rc=1; fi
 rm -rf -- "$WORK"
 echo "BACKUP=$BACKUP"
 exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
for f in "${FILES[@]}"; do
 test -f "$LIVE/$f" && test ! -L "$LIVE/$f"
 test "$(stat -c %h "$LIVE/$f")" = 1
 gituser show "$BASE:$P/$f" | cmp - "$LIVE/$f"
 cp -p "$LIVE/$f" "$BACKUP/$f"
 gituser show "$EXPECTED:$P/$f" > "$WORK/$f"
done
/var/lib/rakurs/.venv/bin/python -c 'import ast,sys;[ast.parse(open(p).read()) for p in sys.argv[1:]]' "$WORK/"*.py
systemctl is-active --quiet "$UNIT"
systemctl is-active --quiet "$CACHE_TIMER"
BEFORE=$(identity)
HTTP_BASE=$(http)
case "$HTTP_BASE" in 303|401) ;; *) exit 1;; esac
systemctl stop "$CACHE_TIMER"
TIMER_STOPPED=1
test "$(systemctl show "$CACHE_UNIT" -p ActiveState --value)" = inactive
ARMED=1
systemctl stop "$UNIT"
for f in "${FILES[@]}"; do
 temp=$(mktemp "$LIVE/.g4.XXXXXXXX")
 install -o "$(stat -c %u "$BACKUP/$f")" -g "$(stat -c %g "$BACKUP/$f")" -m "$(stat -c %a "$BACKUP/$f")" "$WORK/$f" "$temp"
 mv -fT "$temp" "$LIVE/$f"
 cmp "$WORK/$f" "$LIVE/$f"
done
systemctl start "$UNIT"
ready
runuser -u rakurs -- env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 25s /var/lib/rakurs/.venv/bin/python -B - <<'PY'
from standalone import app as web,site_history as sh
from datetime import timedelta
from time import monotonic
import json
with web.app.app_context():
    cutoff=web.one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
    devices=web.parallel_registered_devices()
    lo=cutoff-timedelta(hours=1);hi=cutoff
    started=monotonic()
    report=sh.load(web.open_db,devices,lo,hi,use_materialized=True)
    assert report["scenarios"] and report["start"]==lo and report["end"]==hi
    revision=sh.data_revision(report)
    for scope in sh.SCOPES:
        s=report["scenarios"][scope]
        assert s["covered_seconds"]+s["excluded_seconds"]==3600
        assert s["buckets"][0]["start"]==lo and s["buckets"][-1]["end"]==hi
        assert all(a["end"]==b["start"] for a,b in zip(s["buckets"],s["buckets"][1:]))
    csv=sh.csv_rows(report)
    assert len(csv.splitlines())==1+5*sum(len(s["buckets"]) for s in report["scenarios"].values())
    print("G5_LIVE",json.dumps({"coverage":{k:str(v["coverage_pct"]) for k,v in report["scenarios"].items()},
          "history_origin":report.get("history_origin","raw"),"data_revision":revision,"csv_bytes":len(csv.encode()),
          "elapsed_ms":round((monotonic()-started)*1000,2),"performance":report["performance"]}))
print("G5_INTEGRATED_RUNTIME=PASS")
PY
test "$BEFORE" = "$(identity)"
systemctl start "$CACHE_TIMER"
systemctl is-active --quiet "$CACHE_TIMER"
TIMER_STOPPED=0
COMMITTED=1
echo G5_INTEGRATED_DEPLOY=PASS
echo COLLECTOR_DECODER_NGINX_UNCHANGED=PASS
echo MYSQL_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo G5_RESTORE_AND_PERFORMANCE_ACCEPTANCE=PENDING
ROOT
