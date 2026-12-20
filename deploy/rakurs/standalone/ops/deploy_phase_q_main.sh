#!/usr/bin/env bash
# RAKURS: install only the bounded FC03 phase-Q companion and accept live archives.
set -Eeuo pipefail
umask 077
BASE=98fe346b398c911bfae47847894fe97c19b45aa3
PREFIX=deploy/rakurs/standalone
HELPER=$PREFIX/ops/deploy_phase_q_main.sh
ACCEPT=tests/manual_rakurs_phase_q_acceptance.py
FILES=(paired_capture.py poll_worker.py)
DEST=/opt/rakurs-poller/standalone
UNIT=rakurs-poller.service
sha_ok(){ [[ "$1" =~ ^[0-9a-f]{40}$ ]]; }

if [[ "${1:-}" != --root ]]; then
    TARGET=${1:?exact main SHA}
    RELEASE=${2:?release run}
    INFRA=${3:?infrastructure run}
    [[ $# == 3 && "$RELEASE" =~ ^[0-9]+$ && "$INFRA" =~ ^[0-9]+$ && "$RELEASE" != "$INFRA" ]]
    sha_ok "$TARGET"
    cd "$HOME/deye-monitoring-src"
    REPO=$PWD
    OPERATOR=$(id -un)
    REPORT="$HOME/RAKURS-PHASE-Q-DEPLOY-$(date +%Y%m%d-%H%M%S).log"
    exec > >(tee -a "$REPORT") 2>&1
    trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
    git fetch origin main
    test "$(git rev-parse origin/main)" = "$TARGET"
    test "$(git branch --show-current)" = main
    test -z "$(git status --porcelain)"
    test "$(git rev-parse HEAD)" = "$BASE"
    git merge-base --is-ancestor "$BASE" "$TARGET"
    for RUN in "$RELEASE" "$INFRA"; do
        if [[ "$RUN" == "$RELEASE" ]]; then NAME="RAKURS release gate"; else NAME="RAKURS infrastructure and protocol"; fi
        META=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status --jq '[.workflowName,.headSha,.headBranch,.event,.status]|join("|")')
        [[ "$META" == "$NAME|$TARGET|main|push|"* ]]
        if [[ "$META" != *"|completed" ]]; then timeout 1200 gh run watch "$RUN" --repo Ivital/ha-solarman --exit-status; fi
        RESULT=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
        echo "$RUN: $RESULT"
        test "$RESULT" = "$NAME|$TARGET|main|push|completed|success"
    done
    gh run view "$RELEASE" --repo Ivital/ha-solarman --json jobs --jq '.jobs[] | [.name,.conclusion] | @tsv' | grep -Fx $'regression\tsuccess'
    echo CI_GATE=PASS
    sudo -v
    git show "$TARGET:$HELPER" | sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$REPO" "$OPERATOR" "$TARGET"
    git merge --ff-only "$TARGET"
    test "$(git rev-parse HEAD)" = "$TARGET"
    echo "POLL_RELEASE_ACCEPTED_SHA=$TARGET"
    exit
fi

[[ $EUID == 0 && $# == 4 ]]
REPO=$2 OPERATOR=$3 TARGET=$4
sha_ok "$TARGET"
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
test "$(gituser rev-parse origin/main)" = "$TARGET"
test "$(gituser branch --show-current)" = main
test "$(gituser rev-parse HEAD)" = "$BASE"
test -z "$(gituser status --porcelain)"
gituser merge-base --is-ancestor "$BASE" "$TARGET"
for f in "${FILES[@]}"; do
    test "$(gituser diff --name-status "$BASE" "$TARGET" -- "$PREFIX/$f")" = $'M\t'"$PREFIX/$f"
    [[ -f "$DEST/$f" && ! -L "$DEST/$f" && "$(realpath "$DEST/$f")" == "$DEST/$f" && "$(stat -c %h "$DEST/$f")" == 1 ]]
done
while IFS= read -r path; do
    case "$path" in
        "$PREFIX/paired_capture.py"|"$PREFIX/poll_worker.py"|"$HELPER"|"$ACCEPT"|tests/test_rakurs_paired_capture.py|tests/test_rakurs_fast_paired.py|tests/test_rakurs_v100_cadence.py) ;;
        *) echo "OUT_OF_SCOPE=$path"; exit 1;;
    esac
done < <(gituser diff --name-only "$BASE" "$TARGET")
systemctl is-active --quiet "$UNIT"
test "$(systemctl show "$UNIT" -p User --value)" = rakurs-poller
test "$(systemctl show "$UNIT" -p WorkingDirectory --value)" = /opt/rakurs-poller
[[ "$(systemctl show "$UNIT" -p ExecStart --value)" == *"standalone.poll_worker --run"* ]]
OTHER=(rakurs-standalone.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer)
for service in "${OTHER[@]}"; do systemctl is-active --quiet "$service"; done
identity(){ systemctl show "${OTHER[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
BEFORE=$(identity)
OLD_PID=$(systemctl show "$UNIT" -p MainPID --value)
WEB_PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$OLD_PID" =~ ^[1-9][0-9]*$ && "$WEB_PID" =~ ^[1-9][0-9]*$ ]]
# Select only non-secret commissioned flags from the running service.
flag(){ tr '\0' '\n' < "/proc/$OLD_PID/environ" | sed -n "s/^$1=//p"; }
for k in RAKURS_POLL_COMMISSIONED RAKURS_RAW_GROUP_CAPTURE_APPROVED RAKURS_FULL_REGISTER_SCAN_APPROVED RAKURS_PAIRED_SNAPSHOT_APPROVED RAKURS_WIDE_PAIRED_APPROVED; do
    test "$(flag "$k")" = YES
done
FAST=$(flag RAKURS_FAST_PAIRED_INTERVAL_SECONDS)
[[ "$FAST" =~ ^[1-9][0-9]$ && "$FAST" -ge 10 && "$FAST" -le 60 ]]
COUNTERS=$(flag RAKURS_PAIRED_COUNTERS_APPROVED)
[[ "$COUNTERS" == YES && "$(flag RAKURS_WIDE_COUNTERS_APPROVED)" == YES ]] || COUNTERS=NO
echo "FAST_INTERVAL_SECONDS=$FAST COUNTERS=$COUNTERS"
WORK=$(mktemp -d)
BACKUP=
ARMED=0
STAGED=
replace(){
    local source=$1 f=$2
    STAGED=$(mktemp "$DEST/.$f.XXXXXXXX")
    cp --preserve=mode,ownership,timestamps -- "$source" "$STAGED"
    cmp "$source" "$STAGED"
    mv -fT "$STAGED" "$DEST/$f"
    STAGED=
}
restore(){
    systemctl stop "$UNIT" || return 1
    local f
    for f in "${FILES[@]}"; do
        replace "$BACKUP/$f" "$f" || return 1
        cmp "$BACKUP/$f" "$DEST/$f" || return 1
    done
    systemctl start "$UNIT" || return 1
    systemctl is-active --quiet "$UNIT"
}
finish(){
    local rc=$?
    trap - EXIT INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        rc=1
    fi
    if [[ -n "$STAGED" ]]; then rm -f -- "$STAGED"; fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p "$WORK/base" "$WORK/new"
for f in "${FILES[@]}"; do
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    gituser show "$TARGET:$PREFIX/$f" > "$WORK/new/$f"
    cmp "$WORK/base/$f" "$DEST/$f"
    /opt/rakurs-poller/.venv/bin/python -B -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/new/$f"
done
gituser show "$TARGET:$ACCEPT" > "$WORK/live.py"
/var/lib/rakurs/.venv/bin/python -B -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/live.py"
echo POLLER_BASELINE_AND_SYNTAX=PASS
BACKUP=$(mktemp -d /var/backups/rakurs-phase-q.XXXXXXXX)
for f in "${FILES[@]}"; do
    cp -a -- "$DEST/$f" "$BACKUP/$f"
    cmp "$WORK/base/$f" "$BACKUP/$f"
    chown --reference="$DEST/$f" "$WORK/new/$f"
    chmod --reference="$DEST/$f" "$WORK/new/$f"
done
printf '%s\n' "$BASE" > "$BACKUP/base-sha"
printf '%s\n' "$TARGET" > "$BACKUP/target-sha"
echo "BACKUP=$BACKUP"
ARMED=1
systemctl stop "$UNIT"
test "$(systemctl show "$UNIT" -p MainPID --value)" = 0
for f in "${FILES[@]}"; do
    replace "$WORK/new/$f" "$f"
    cmp "$WORK/new/$f" "$DEST/$f"
done
START=$(date -u +%Y-%m-%dT%H:%M:%S.%6N)
systemctl start "$UNIT"
NEW_PID=$(systemctl show "$UNIT" -p MainPID --value)
[[ "$NEW_PID" =~ ^[1-9][0-9]*$ && "$NEW_PID" != "$OLD_PID" ]]
# Observe several configured fast intervals and reject missing companions,
# stale core data or loss of the pre-existing BMS/counter lane.
HOLD=$((5*FAST+15))
# Observe at least six independent 30-second counter opportunities.
if (( HOLD<180 )); then HOLD=180; fi
echo "PHASE_Q_ACCEPTANCE_WAIT_SECONDS=$HOLD"
for ((i=0;i<HOLD;i++)); do
    sleep 1
    systemctl is-active --quiet "$UNIT"
    test "$(systemctl show "$UNIT" -p MainPID --value)" = "$NEW_PID"
done
runuser -u rakurs -- env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 \
    /var/lib/rakurs/.venv/bin/python -B - "$WEB_PID" "$START" "$FAST" "$COUNTERS" < "$WORK/live.py"
for f in "${FILES[@]}"; do cmp "$WORK/new/$f" "$DEST/$f"; done
test "$(identity)" = "$BEFORE"
systemctl is-active --quiet "$UNIT"
test "$(systemctl show "$UNIT" -p MainPID --value)" = "$NEW_PID"
ARMED=0
echo "POLLER_PID_BEFORE=$OLD_PID"
echo "POLLER_PID_AFTER=$NEW_PID"
echo OTHER_CORE_SERVICES_UNCHANGED=PASS
echo DEPLOYMENT_DIRECT_MYSQL_WRITES=0
echo DEPLOYMENT_MODBUS_WRITE_COMMANDS=0
echo PHASE_Q_POLLER_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
