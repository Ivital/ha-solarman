#!/usr/bin/env bash
# Install only the isolated MPPT worker from exact green main.
set -Eeuo pipefail
umask 077
BASE=18a4de8c82a76b585210bf30cbefb7ffad981d88
EXPECTED=$1 RELEASE_RUN=$2 INFRA_RUN=$3
[[ $# == 3 && "$EXPECTED" =~ ^[0-9a-f]{40}$ && "$RELEASE_RUN" =~ ^[0-9]+$ && "$INFRA_RUN" =~ ^[0-9]+$ && "$RELEASE_RUN" != "$INFRA_RUN" ]]
cd "$HOME/deye-monitoring-src"
REPO=$PWD P=deploy/rakurs/standalone
REPORT="$HOME/RAKURS-V170-MPPT-AUTOMATIC-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
case "$(git rev-parse HEAD)" in "$BASE"|"$EXPECTED") ;; *) exit 1;; esac
git merge-base --is-ancestor "$BASE" "$EXPECTED"
while read -r f; do
    case "$f" in
      "$P/mppt_rollup.py"|"$P/mppt_rollup_schema.sql"|"$P/rollup-systemd/rakurs-mppt-rollup.service"|"$P/rollup-systemd/rakurs-mppt-rollup.timer"|"$P/ops/deploy_v170_mppt_rollup_main.sh"|tests/test_rakurs_mppt_rollup.py|docs/*) ;;
      *) echo "OUT_OF_SCOPE=$f"; exit 1;;
    esac
done < <(git diff --name-only "$BASE" "$EXPECTED")
for RUN in "$RELEASE_RUN" "$INFRA_RUN"; do
    if [[ "$RUN" == "$RELEASE_RUN" ]]; then NAME="RAKURS release gate"; else NAME="RAKURS infrastructure and protocol"; fi
    RESULT=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
    echo "$RUN: $RESULT"
    test "$RESULT" = "$NAME|$EXPECTED|main|push|completed|success"
done
echo CI_GATE=PASS
sudo -v
git merge --ff-only "$EXPECTED"
sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- "$REPO" "$(id -un)" "$EXPECTED" <<'ROOT'
set -Eeuo pipefail
umask 077
REPO=$1 OPERATOR=$2 EXPECTED=$3
LIVE=/opt/rakurs-mppt-rollup
UNIT=rakurs-mppt-rollup.service
TIMER=rakurs-mppt-rollup.timer
STAGE=$(mktemp -d /opt/.rakurs-mppt-rollup.XXXXXXXX)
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
        rm -f "/etc/systemd/system/$TIMER" "/etc/systemd/system/$UNIT"
        systemctl daemon-reload
        rm -rf -- "$LIVE"
        echo MPPT_WORKER_ROLLBACK=COMPLETE
        echo DERIVED_ROWS_IF_COMMITTED=PRESERVED
    fi
    rm -rf -- "$STAGE"
    exit "$rc"
}
trap finish EXIT
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test ! -e "$LIVE" && test ! -L "$LIVE"
for f in "$UNIT" "$TIMER"; do
    test "$(systemctl show "$f" -p LoadState --value)" = not-found
    test ! -e "/etc/systemd/system/$f" && test ! -L "/etc/systemd/system/$f"
done
test -d /opt/rakurs-rollup/packages
test "$(stat -c '%u:%a:%F' /etc/rakurs/pv-topology.json)" = '0:640:regular file'
BEFORE=$(identity)
gituser archive "$EXPECTED" deploy/rakurs | tar -x -C "$STAGE"
chmod -R a+rX "$STAGE"
chmod 755 "$STAGE"
runuser -u rakurs-rollup -- env PYTHONPATH="$STAGE/deploy/rakurs:/opt/rakurs-rollup/packages" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -S -c 'from standalone import mppt_rollup; print("MPPT_STAGED_IMPORT=PASS")'
ARMED=1
mv -T "$STAGE" "$LIVE"
for f in "$UNIT" "$TIMER"; do
    install -o root -g root -m 0644 "$LIVE/deploy/rakurs/standalone/rollup-systemd/$f" "/etc/systemd/system/$f"
done
systemd-analyze verify "/etc/systemd/system/$UNIT" "/etc/systemd/system/$TIMER"
systemctl daemon-reload
if ! systemctl start "$UNIT"; then
    journalctl -u "$UNIT" -n 30 --no-pager -o cat
    exit 1
fi
systemctl show "$UNIT" -p Result -p ExecMainStatus
test "$(systemctl show "$UNIT" -p Result --value)" = success
journalctl -u "$UNIT" -n 15 --no-pager -o cat
systemctl enable --now "$TIMER"
systemctl is-active --quiet "$TIMER"
systemctl is-enabled "$TIMER"
systemctl list-timers "$TIMER" --no-pager
test "$BEFORE" = "$(identity)"
COMMITTED=1
echo MPPT_AUTOMATIC_ROLLUP=PASS
echo COLLECTORS_WEB_UNCHANGED=PASS
echo MYSQL_WRITES=DERIVED_MPPT_ONLY
echo MODBUS_COMMANDS_SENT=0
ROOT
