#!/usr/bin/env bash
# Install one NASA module from exact green main; no other service restart.
set -Eeuo pipefail
umask 077
BASE=c43a55b1d3c2f906aca6519b849c74afec47e203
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
 "$P/weather_history.py"|"$P/ops/deploy_v170_nasa_recent_met_main.sh"|tests/test_rakurs_weather_history.py) ;;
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
LIVE=/opt/rakurs/standalone/weather_history.py
WORK=$(mktemp -d /opt/.rakurs-nasa-recent.XXXXXXXX)
ARMED=0 COMMITTED=0
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
finish(){
 local rc=$?
 trap - EXIT
 set +e
 if (( ARMED && ! COMMITTED )); then
   cp -p "$WORK/old.py" "$LIVE.rollback"
   mv -fT "$LIVE.rollback" "$LIVE"
   echo NASA_MODULE_ROLLBACK=ATTEMPTED
 fi
 rm -rf "$WORK"
 exit "$rc"
}
trap finish EXIT
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test -f "$LIVE" && test ! -L "$LIVE"
test "$(stat -c %h "$LIVE")" = 1
gituser show "$BASE:$P/weather_history.py" | cmp - "$LIVE"
cp -p "$LIVE" "$WORK/old.py"
gituser show "$EXPECTED:$P/weather_history.py" > "$WORK/new.py"
python3 -c 'import ast,sys;ast.parse(open(sys.argv[1]).read())' "$WORK/new.py"
ARMED=1
install -o "$(stat -c %u "$LIVE")" -g "$(stat -c %g "$LIVE")" -m "$(stat -c %a "$LIVE")" "$WORK/new.py" "$LIVE.new"
mv -fT "$LIVE.new" "$LIVE"
cmp "$WORK/new.py" "$LIVE"
systemctl is-active --quiet rakurs-nasa-daily.timer
systemctl is-active --quiet rakurs-nasa-weekly.timer
COMMITTED=1
echo NASA_RECENT_MET_DEPLOY=PASS
echo MYSQL_WRITES=0
ROOT
