#!/usr/bin/env bash
# Upgrade only the installed MPPT worker, from a pinned green main.
set -Eeuo pipefail
umask 077
BASE=5e71a057f0be00b45884f3bceedaf214e39d0f79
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
 "$P/mppt_rollup.py"|"$P/rollup-systemd/rakurs-mppt-rollup.service"|"$P/ops/update_v170_mppt_rollup_main.sh"|tests/test_rakurs_mppt_rollup.py) ;;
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
LIVE=/opt/rakurs-mppt-rollup
UNIT=rakurs-mppt-rollup.service
TIMER=rakurs-mppt-rollup.timer
TARGET="$LIVE/$P/mppt_rollup.py"
SYSTEM_UNIT="/etc/systemd/system/$UNIT"
INSTALLED_UNIT="$LIVE/$P/rollup-systemd/$UNIT"
WORK=$(mktemp -d /opt/.rakurs-mppt-update.XXXXXXXX)
ARMED=0 STOPPED=0 COMMITTED=0
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
finish(){
 local rc=$?
 trap - EXIT
 set +e
 if (( ARMED && ! COMMITTED )); then
   install -o root -g root -m 0644 "$WORK/old.py" "$TARGET.rollback"
   mv -T "$TARGET.rollback" "$TARGET"
   install -o root -g root -m 0644 "$WORK/old.service" "$SYSTEM_UNIT"
   install -o root -g root -m 0644 "$WORK/old.service" "$INSTALLED_UNIT"
   systemctl daemon-reload
   echo MPPT_UPDATE_ROLLBACK=ATTEMPTED
 fi
 if (( STOPPED && ! COMMITTED )); then systemctl start "$TIMER"; fi
 rm -rf -- "$WORK"
 exit "$rc"
}
trap finish EXIT
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
systemctl is-active --quiet "$TIMER"
gituser show "$BASE:$P/mppt_rollup.py" | cmp - "$TARGET"
gituser show "$BASE:$P/rollup-systemd/$UNIT" | cmp - "$SYSTEM_UNIT"
cmp "$SYSTEM_UNIT" "$INSTALLED_UNIT"
cp "$TARGET" "$WORK/old.py"
cp "$SYSTEM_UNIT" "$WORK/old.service"
gituser show "$EXPECTED:$P/mppt_rollup.py" > "$WORK/new.py"
gituser show "$EXPECTED:$P/rollup-systemd/$UNIT" > "$WORK/$UNIT"
python3 -c 'import ast,sys;ast.parse(open(sys.argv[1]).read())' "$WORK/new.py"
systemctl stop "$TIMER"
STOPPED=1
test "$(systemctl show "$UNIT" -p ActiveState --value)" = inactive
ARMED=1
install -o root -g root -m 0644 "$WORK/new.py" "$TARGET.new"
mv -T "$TARGET.new" "$TARGET"
install -o root -g root -m 0644 "$WORK/$UNIT" "$SYSTEM_UNIT"
install -o root -g root -m 0644 "$WORK/$UNIT" "$INSTALLED_UNIT"
systemd-analyze verify "$SYSTEM_UNIT"
systemctl daemon-reload
runuser -u rakurs-rollup -- env PYTHONPATH="$LIVE/deploy/rakurs:/opt/rakurs-rollup/packages" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -S -c 'from standalone.mppt_rollup import bounded_stream_query'
systemctl start "$TIMER"
systemctl is-active --quiet "$TIMER"
COMMITTED=1
echo MPPT_BOUNDED_HISTORY_UPDATE=PASS
ROOT
