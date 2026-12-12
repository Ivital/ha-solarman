#!/usr/bin/env bash
# Pinned green main, no web or NOAA restart; next forecast invocation imports new code.
set -Eeuo pipefail
umask 077
BASE=7bdd4b7de0fd634c78bc75e4bece3f050444b6eb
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
 "$P/pv_forecast.py"|"$P/mppt_forecast_accuracy.py"|"$P/rakurs-mppt-accuracy.service"|"$P/rakurs-mppt-accuracy.timer"|"$P/ops/deploy_v170_mppt_forecast_accuracy_main.sh"|tests/test_rakurs_mppt_forecast_accuracy.py) ;;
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
WORK=$(mktemp -d /opt/.rakurs-mppt-forecast.XXXXXXXX)
ARMED=0 COMMITTED=0
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
identity(){ systemctl show rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
finish(){
 local rc=$?
 trap - EXIT
 set +e
 if (( ARMED && ! COMMITTED )); then
   systemctl disable --now "$TIMER" 2>/dev/null
   systemctl stop "$UNIT" 2>/dev/null
   cp -p "$WORK/old.py" "$LIVE/.pv-forecast.rollback"
   mv -fT "$LIVE/.pv-forecast.rollback" "$LIVE/pv_forecast.py"
   rm -f "$LIVE/mppt_forecast_accuracy.py" "/etc/systemd/system/$UNIT" "/etc/systemd/system/$TIMER"
   systemctl daemon-reload
   echo MPPT_FORECAST_ROLLBACK=ATTEMPTED
 fi
 rm -rf "$WORK"
 exit "$rc"
}
trap finish EXIT
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test -f "$LIVE/pv_forecast.py" && test ! -L "$LIVE/pv_forecast.py"
test "$(stat -c %h "$LIVE/pv_forecast.py")" = 1
gituser show "$BASE:$P/pv_forecast.py" | cmp - "$LIVE/pv_forecast.py"
test ! -e "$LIVE/mppt_forecast_accuracy.py" && test ! -L "$LIVE/mppt_forecast_accuracy.py"
for f in "$UNIT" "$TIMER"; do
 test "$(systemctl show "$f" -p LoadState --value)" = not-found
 test ! -e "/etc/systemd/system/$f" && test ! -L "/etc/systemd/system/$f"
done
cp -p "$LIVE/pv_forecast.py" "$WORK/old.py"
for f in pv_forecast.py mppt_forecast_accuracy.py "$UNIT" "$TIMER"; do gituser show "$EXPECTED:$P/$f" > "$WORK/$f"; done
/var/lib/rakurs/.venv/bin/python -c 'import ast,sys;[ast.parse(open(p).read()) for p in sys.argv[1:]]' "$WORK/pv_forecast.py" "$WORK/mppt_forecast_accuracy.py"
BEFORE=$(identity)
ARMED=1
# Install reader before publishing forecast module. Existing processes keep their loaded code.
install -o root -g root -m 0644 "$WORK/mppt_forecast_accuracy.py" "$LIVE/.mppt-accuracy.new"
mv -T "$LIVE/.mppt-accuracy.new" "$LIVE/mppt_forecast_accuracy.py"
install -o "$(stat -c %u "$LIVE/pv_forecast.py")" -g "$(stat -c %g "$LIVE/pv_forecast.py")" -m "$(stat -c %a "$LIVE/pv_forecast.py")" "$WORK/pv_forecast.py" "$LIVE/.pv-forecast.new"
mv -T "$LIVE/.pv-forecast.new" "$LIVE/pv_forecast.py"
for f in "$UNIT" "$TIMER"; do install -o root -g root -m 0644 "$WORK/$f" "/etc/systemd/system/$f"; done
systemd-analyze verify "/etc/systemd/system/$UNIT" "/etc/systemd/system/$TIMER"
systemctl daemon-reload
if ! systemctl start "$UNIT"; then journalctl -u "$UNIT" -n 20 --no-pager -o cat; exit 1; fi
test "$(systemctl show "$UNIT" -p Result --value)" = success
journalctl -u "$UNIT" -n 10 --no-pager -o cat
systemctl enable --now "$TIMER"
systemctl is-active --quiet "$TIMER"
test "$BEFORE" = "$(identity)"
COMMITTED=1
echo MPPT_FORECAST_EVIDENCE_DEPLOY=PASS
echo CORE_SERVICES_UNCHANGED=PASS
echo MYSQL_WRITES=0
echo CALIBRATION_APPLIED=0
ROOT
