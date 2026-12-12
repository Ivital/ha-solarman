#!/usr/bin/env bash
# Update the existing read-only accuracy worker only; exact green main.
set -Eeuo pipefail
umask 077
BASE=81b535895660525b602e284e8f75c567aee7d1b1
EXPECTED=$1 RELEASE_RUN=$2 INFRA_RUN=$3
[[ $# == 3 && "$EXPECTED" =~ ^[0-9a-f]{40}$ && "$RELEASE_RUN" =~ ^[0-9]+$ && "$INFRA_RUN" =~ ^[0-9]+$ && "$RELEASE_RUN" != "$INFRA_RUN" ]]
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
 "$P/mppt_forecast_accuracy.py"|"$P/mppt_historical_validation.py"|"$P/mppt_field_evidence.py"|"$P/ops/deploy_v170_mppt_constraint_screen_main.sh"|tests/test_rakurs_mppt_forecast_accuracy.py) ;;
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
UNIT=rakurs-mppt-accuracy.service
TIMER=rakurs-mppt-accuracy.timer
WORK=$(mktemp -d /opt/.rakurs-mppt-history-validation.XXXXXXXX)
ARMED=0 COMMITTED=0 STOPPED=0
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
identity(){ systemctl show rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
finish(){
 local rc=$?
 trap - EXIT
 set +e
 if (( ARMED && ! COMMITTED )); then
   cp -p "$WORK/old.py" "$LIVE/.mppt-accuracy.rollback"
   mv -fT "$LIVE/.mppt-accuracy.rollback" "$LIVE/mppt_forecast_accuracy.py"
   cp -p "$WORK/old-history.py" "$LIVE/.mppt-history.rollback"
   mv -fT "$LIVE/.mppt-history.rollback" "$LIVE/mppt_historical_validation.py"
   cp -p "$WORK/old-field.py" "$LIVE/.mppt-field.rollback"
   mv -fT "$LIVE/.mppt-field.rollback" "$LIVE/mppt_field_evidence.py"
   echo MPPT_CONSTRAINT_SCREEN_ROLLBACK=ATTEMPTED
 fi
 if (( STOPPED && ! COMMITTED )); then systemctl start "$TIMER"; fi
 rm -rf -- "$WORK"
 exit "$rc"
}
trap finish EXIT
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test -f "$LIVE/mppt_forecast_accuracy.py" && test ! -L "$LIVE/mppt_forecast_accuracy.py"
test "$(stat -c %h "$LIVE/mppt_forecast_accuracy.py")" = 1
gituser show "$BASE:$P/mppt_forecast_accuracy.py" | cmp - "$LIVE/mppt_forecast_accuracy.py"
test -f "$LIVE/mppt_field_evidence.py" && test ! -L "$LIVE/mppt_field_evidence.py"
test "$(stat -c %h "$LIVE/mppt_field_evidence.py")" = 1
gituser show "$BASE:$P/mppt_field_evidence.py" | cmp - "$LIVE/mppt_field_evidence.py"
cp -p "$LIVE/mppt_field_evidence.py" "$WORK/old-field.py"
systemctl is-active --quiet "$TIMER"
cp -p "$LIVE/mppt_forecast_accuracy.py" "$WORK/old.py"
test -f "$LIVE/mppt_historical_validation.py" && test ! -L "$LIVE/mppt_historical_validation.py"
test "$(stat -c %h "$LIVE/mppt_historical_validation.py")" = 1
gituser show "$BASE:$P/mppt_historical_validation.py" | cmp - "$LIVE/mppt_historical_validation.py"
cp -p "$LIVE/mppt_historical_validation.py" "$WORK/old-history.py"
for f in mppt_forecast_accuracy.py mppt_historical_validation.py mppt_field_evidence.py; do gituser show "$EXPECTED:$P/$f" > "$WORK/$f"; done
/var/lib/rakurs/.venv/bin/python -c 'import ast,sys;[ast.parse(open(p).read()) for p in sys.argv[1:]]' "$WORK/mppt_forecast_accuracy.py" "$WORK/mppt_historical_validation.py" "$WORK/mppt_field_evidence.py"
BEFORE=$(identity)
systemctl stop "$TIMER"
STOPPED=1
test "$(systemctl show "$UNIT" -p ActiveState --value)" = inactive
ARMED=1
install -o "$(stat -c %u "$LIVE/mppt_field_evidence.py")" -g "$(stat -c %g "$LIVE/mppt_field_evidence.py")" -m "$(stat -c %a "$LIVE/mppt_field_evidence.py")" "$WORK/mppt_field_evidence.py" "$LIVE/.mppt-historical.new"
mv -T "$LIVE/.mppt-historical.new" "$LIVE/mppt_field_evidence.py"
install -o "$(stat -c %u "$LIVE/mppt_historical_validation.py")" -g "$(stat -c %g "$LIVE/mppt_historical_validation.py")" -m "$(stat -c %a "$LIVE/mppt_historical_validation.py")" "$WORK/mppt_historical_validation.py" "$LIVE/.mppt-history.new"
mv -T "$LIVE/.mppt-history.new" "$LIVE/mppt_historical_validation.py"
install -o "$(stat -c %u "$LIVE/mppt_forecast_accuracy.py")" -g "$(stat -c %g "$LIVE/mppt_forecast_accuracy.py")" -m "$(stat -c %a "$LIVE/mppt_forecast_accuracy.py")" "$WORK/mppt_forecast_accuracy.py" "$LIVE/.mppt-accuracy.new"
mv -T "$LIVE/.mppt-accuracy.new" "$LIVE/mppt_forecast_accuracy.py"
if ! systemctl start "$UNIT"; then journalctl -u "$UNIT" -n 20 --no-pager -o cat; exit 1; fi
test "$(systemctl show "$UNIT" -p Result --value)" = success
journalctl -u "$UNIT" -n 8 --no-pager -o cat
systemctl start "$TIMER"
systemctl is-active --quiet "$TIMER"
test "$BEFORE" = "$(identity)"
COMMITTED=1
echo MPPT_CONSTRAINT_SCREEN_DEPLOY=PASS
echo CORE_SERVICES_UNCHANGED=PASS
echo MYSQL_WRITES=0
echo CALIBRATION_APPLIED=0
ROOT
