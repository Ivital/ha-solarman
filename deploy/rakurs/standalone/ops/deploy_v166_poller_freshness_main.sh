#!/usr/bin/env bash
# V166: narrowly scoped poller refresh; no configuration or hardware write commands.
set -Eeuo pipefail
umask 077
BASE=74925cb31b7dcd54f39ec2f0bc5f5a6739ee48d4
AUDIT=14589deb2ff6e88b9fd5e20cb24987a7035d9c25
PREFIX=deploy/rakurs/standalone
SOURCE=$PREFIX/full_register_scan.py
HELPER=$PREFIX/ops/deploy_v166_poller_freshness_main.sh
DEST=/opt/rakurs-poller/standalone/full_register_scan.py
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
    REPORT="$HOME/RAKURS-V166-POLLER-FRESHNESS-$(date +%Y%m%d-%H%M%S).log"
    exec > >(tee -a "$REPORT") 2>&1
    trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
    git fetch origin main
    test "$(git rev-parse origin/main)" = "$TARGET"
    test "$(git branch --show-current)" = main
    test -z "$(git status --porcelain)"
    case "$(git rev-parse HEAD)" in "$BASE"|"$AUDIT"|"$TARGET") ;; *) echo UNEXPECTED_LOCAL_HEAD; exit 1;; esac
    git merge-base --is-ancestor "$AUDIT" "$TARGET"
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
test -z "$(gituser status --porcelain)"
gituser merge-base --is-ancestor "$AUDIT" "$TARGET"
test "$(gituser diff --name-status "$BASE" "$TARGET" -- "$SOURCE")" = $'M\t'"$SOURCE"
while IFS= read -r path; do
    case "$path" in
        "$SOURCE"|"$HELPER"|tests/test_rakurs_full_register_scan.py|tests/manual_rakurs_v166_register_cadence.py|tests/manual_rakurs_v166_field_cadence.py) ;;
        *) echo "OUT_OF_SCOPE=$path"; exit 1;;
    esac
done < <(gituser diff --name-only "$BASE" "$TARGET")
[[ -f "$DEST" && ! -L "$DEST" && "$(realpath "$DEST")" == "$DEST" && "$(stat -c %h "$DEST")" == 1 ]]
systemctl is-active --quiet "$UNIT"
test "$(systemctl show "$UNIT" -p User --value)" = rakurs-poller
test "$(systemctl show "$UNIT" -p WorkingDirectory --value)" = /opt/rakurs-poller
[[ "$(systemctl show "$UNIT" -p ExecStart --value)" == *"standalone.poll_worker --run"* ]]
OTHER=(rakurs-standalone.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer)
for service in "${OTHER[@]}"; do systemctl is-active --quiet "$service"; done
identity(){ systemctl show "${OTHER[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
BEFORE=$(identity)
OLD_PID=$(systemctl show "$UNIT" -p MainPID --value)
[[ "$OLD_PID" =~ ^[1-9][0-9]*$ ]]
WORK=$(mktemp -d)
BACKUP=
ARMED=0
STAGED=
replace(){
    local source=$1
    STAGED=$(mktemp "$(dirname "$DEST")/.full_register_scan.XXXXXXXX")
    cp --preserve=mode,ownership,timestamps -- "$source" "$STAGED"
    cmp "$source" "$STAGED"
    mv -fT "$STAGED" "$DEST"
    STAGED=
}
restore(){
    systemctl stop "$UNIT" || return 1
    replace "$BACKUP/full_register_scan.py" || return 1
    cmp "$BACKUP/full_register_scan.py" "$DEST" || return 1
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
gituser show "$BASE:$SOURCE" > "$WORK/base.py"
gituser show "$TARGET:$SOURCE" > "$WORK/new.py"
cmp "$WORK/base.py" "$DEST"
/opt/rakurs-poller/.venv/bin/python -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/new.py"
echo POLLER_BASELINE_AND_SYNTAX=PASS
BACKUP=$(mktemp -d /var/backups/rakurs-poller-freshness.XXXXXXXX)
cp -a -- "$DEST" "$BACKUP/full_register_scan.py"
cmp "$WORK/base.py" "$BACKUP/full_register_scan.py"
printf '%s\n' "$BASE" > "$BACKUP/base-sha"
printf '%s\n' "$TARGET" > "$BACKUP/target-sha"
echo "BACKUP=$BACKUP"
# Inherit ownership and permissions from the approved installed source.
chown --reference="$DEST" "$WORK/new.py"
chmod --reference="$DEST" "$WORK/new.py"
ARMED=1
systemctl stop "$UNIT"
test "$(systemctl show "$UNIT" -p MainPID --value)" = 0
replace "$WORK/new.py"
cmp "$WORK/new.py" "$DEST"
systemctl start "$UNIT"
NEW_PID=$(systemctl show "$UNIT" -p MainPID --value)
[[ "$NEW_PID" =~ ^[1-9][0-9]*$ && "$NEW_PID" != "$OLD_PID" ]]
# Catch startup failures/restart loops without repeating the full-day archive test.
for i in {1..12}; do
    sleep 1
    systemctl is-active --quiet "$UNIT"
    test "$(systemctl show "$UNIT" -p MainPID --value)" = "$NEW_PID"
done
cmp "$WORK/new.py" "$DEST"
test "$(identity)" = "$BEFORE"
ARMED=0
echo "POLLER_PID_BEFORE=$OLD_PID"
echo "POLLER_PID_AFTER=$NEW_PID"
echo OTHER_CORE_SERVICES_UNCHANGED=PASS
echo "DEPLOYMENT_DIRECT_MYSQL_WRITES=0"
echo "DEPLOYMENT_MODBUS_WRITE_COMMANDS=0"
echo V166_POLLER_FRESHNESS_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
