#!/usr/bin/env bash
# Narrow Grid backend release after the installed import-web release.
set -Eeuo pipefail
umask 077
P=deploy/rakurs/standalone
HELPER=$P/ops/deploy_grid_cold_main.sh
BASE=64c450a93e41963c70876fe4b053f7ba92dc3ff6
if [[ ${1:-} != --root ]]; then
    REV=${1:?exact main SHA}; RELEASE=${2:?release gate}; INFRA=${3:?infrastructure run}
    [[ $# == 3 && "$REV" =~ ^[a-f0-9]{40}$ && "$RELEASE" =~ ^[0-9]+$ && "$INFRA" =~ ^[0-9]+$ ]]
    git fetch origin main
    [[ "$(git rev-parse origin/main)" == "$REV" ]]
    for spec in "$RELEASE:RAKURS release gate" "$INFRA:RAKURS infrastructure and protocol"; do
        id=${spec%%:*}; name=${spec#*:}
        result=$(gh run view "$id" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
        [[ "$result" == "$name|$REV|main|push|completed|success" ]]
    done
    echo CI_GATE=PASS
    sudo -v
    git show "$REV:$HELPER" |
        sudo -n flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$PWD" "$(id -un)" "$REV"
    exit
fi
[[ $# == 4 && $EUID == 0 ]]
REPO=$2 OPERATOR=$3 REV=$4
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
[[ "$REV" =~ ^[a-f0-9]{40}$ && "$(gituser rev-parse origin/main)" == "$REV" ]]
gituser merge-base --is-ancestor "$BASE" "$REV"
WEB=/opt/rakurs/standalone
UNIT=rakurs-standalone.service
DOMAIN=rakurs.zakryttya.org.ua
FILES=(archive_integrity.py common_load_profile.py)
CORE=(rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer rakurs-import-dispatch.socket rakurs-import-dispatch.service)
TIMER=rakurs-import-worker.timer
WORKER=rakurs-import-worker.service
identity(){ systemctl show "${CORE[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
http_status(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN$1"; }
ready(){
    local i
    for i in {1..20}; do
        if systemctl is-active --quiet "$UNIT" &&
            [[ "$(http_status /api/v1/status || true)" == "$HTTP_BASE" &&
               "$(http_status /api/v1/import-jobs || true)" == "$IMPORT_BASE" ]]; then return 0; fi
        sleep 1
    done
    return 1
}
WORK=$(mktemp -d)
BACKUP=
ARMED=0
replace(){
    local src=$1 dst=$2 temp
    temp=$(mktemp "$(dirname "$dst")/.grid-release.XXXXXXXX") || return 1
    if ! cp -a -- "$dst" "$temp" || ! cat "$src" > "$temp" || ! mv -fT "$temp" "$dst"; then
        rm -f -- "$temp"
        return 1
    fi
}
rollback(){
    systemctl stop "$UNIT" || return 1
    local f
    for f in "${FILES[@]}"; do
        replace "$BACKUP/$f" "$WEB/$f" || return 1
        cmp -s "$BACKUP/$f" "$WEB/$f" || return 1
    done
    systemctl start "$UNIT" && ready
}
finish(){
    local rc=$?
    trap - EXIT INT TERM
    set +e
    if ((ARMED)); then
        if rollback; then echo GRID_COLD_ROLLBACK=PASS; else echo "GRID_COLD_ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        rc=1
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# Reject any other release payload rather than implicitly installing it.
gituser diff --name-only "$BASE" "$REV" > "$WORK/changed"
while IFS= read -r path; do
    case "$path" in
        "$P/archive_integrity.py"|"$P/common_load_profile.py"|"$HELPER"|tests/*|docs/*) ;;
        *) echo "OUT_OF_SCOPE=$path"; exit 1 ;;
    esac
done < "$WORK/changed"
for f in app.py import_job_api.py "${FILES[@]}"; do
    [[ -f "$WEB/$f" && ! -L "$WEB/$f" ]]
    gituser show "$BASE:$P/$f" > "$WORK/base-$f"
    cmp -s "$WORK/base-$f" "$WEB/$f" || { echo "BASELINE_MISMATCH=$f"; exit 1; }
    echo "INSTALLED_MATCH=$f"
done
for f in "${FILES[@]}"; do
    [[ "$(stat -c %h "$WEB/$f")" == 1 ]]
    [[ "$(gituser ls-tree "$REV" -- "$P/$f" | cut -d' ' -f1)" == 100644 ]]
    gituser show "$REV:$P/$f" > "$WORK/$f"
    ! cmp -s "$WORK/base-$f" "$WORK/$f"
    /var/lib/rakurs/.venv/bin/python -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/$f"
done
for u in "$UNIT" "${CORE[@]}"; do systemctl is-active --quiet "$u"; done
[[ "$(systemctl show "$TIMER" -p ActiveState --value)" == inactive ]]
[[ "$(systemctl is-enabled "$TIMER" 2>/dev/null || true)" == disabled ]]
[[ "$(systemctl show "$WORKER" -p ActiveState --value)" == inactive ]]
HTTP_BASE=$(http_status /api/v1/status)
IMPORT_BASE=$(http_status /api/v1/import-jobs)
[[ "$HTTP_BASE" == 303 || "$HTTP_BASE" == 401 ]]
[[ "$IMPORT_BASE" == "$HTTP_BASE" ]]
BEFORE=$(identity)
BACKUP=$(mktemp -d /var/backups/rakurs-grid-cold.XXXXXXXX)
for f in "${FILES[@]}"; do cp -a -- "$WEB/$f" "$BACKUP/$f"; cmp -s "$WEB/$f" "$BACKUP/$f"; done
echo "BACKUP=$BACKUP"
ARMED=1
systemctl stop "$UNIT"
for f in "${FILES[@]}"; do replace "$WORK/$f" "$WEB/$f"; cmp -s "$WORK/$f" "$WEB/$f"; done
systemctl start "$UNIT"
ready
[[ "$(identity)" == "$BEFORE" ]]
[[ "$(systemctl show "$TIMER" -p ActiveState --value)" == inactive ]]
[[ "$(systemctl is-enabled "$TIMER" 2>/dev/null || true)" == disabled ]]
[[ "$(systemctl show "$WORKER" -p ActiveState --value)" == inactive ]]
ARMED=0
echo "GRID_COLD_DEPLOY=PASS SHA=$REV"
echo "WEB_RESTART=YES OTHER_SERVICES_RESTARTED=0 IMPORT_TIMER_ENABLED=NO ARCHIVE_WRITES=0"
