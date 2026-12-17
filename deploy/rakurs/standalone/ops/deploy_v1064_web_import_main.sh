#!/usr/bin/env bash
# Update only the isolated web import archive verifier; no SQL or service changes.
set -Eeuo pipefail
umask 077
P=deploy/rakurs/standalone
HELPER=$P/ops/deploy_v1064_web_import_main.sh
BASE=81084a759d2c31c994522f905ba0317e940e1ae9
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
    sudo -v
    git show "$REV:$HELPER" | sudo -n flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$PWD" "$(id -un)" "$REV"
    exit
fi
[[ $# == 4 && $EUID == 0 ]]
REPO=$2 OPERATOR=$3 REV=$4
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
[[ "$REV" =~ ^[a-f0-9]{40}$ && "$(gituser rev-parse origin/main)" == "$REV" ]]
gituser merge-base --is-ancestor "$BASE" "$REV"
W=/opt/rakurs-import-worker
D=/opt/rakurs-import-dispatch
FILES=(tests/rakurs_import_replay.py)
UNITS=(rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service rakurs-import-dispatch.socket rakurs-import-dispatch.service)
identity(){ systemctl show "${UNITS[@]}" -p Id -p MainPID -p ActiveEnterTimestampMonotonic; }
for u in "${UNITS[@]}"; do systemctl is-active --quiet "$u"; done
[[ -f /run/rakurs-import-worker/executor.lock && ! -L /run/rakurs-import-worker/executor.lock ]]
exec 9</run/rakurs-import-worker/executor.lock
flock -n 9
[[ "$(systemctl show rakurs-import-worker.service -p ActiveState --value)" == inactive ]]
[[ "$(systemctl show rakurs-import-derived.service -p ActiveState --value)" =~ ^(inactive|failed)$ ]]
BEFORE=$(identity)
BACKUP=$(mktemp -d /var/backups/rakurs-v1064-import.XXXXXXXX)
for root in "$W" "$D"; do
    for f in "${FILES[@]}"; do
        dst="$root/$f"
        [[ "$(realpath "$dst")" == "$dst" && "$(stat -c '%U:%G:%a:%h' "$dst")" == root:root:644:1 ]]
        gituser show "$BASE:$f" | cmp -s - "$dst"
        install -D -m 0600 "$dst" "$BACKUP$root/$f"
    done
done
for f in "${FILES[@]}"; do
    mkdir -p "$BACKUP/new/$(dirname "$f")"
    gituser show "$REV:$f" > "$BACKUP/new/$f"
    python3 -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$BACKUP/new/$f"
done
replace(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.v1064.XXXXXXXX") || return 1
    if ! install -o root -g root -m 0644 "$src" "$tmp" || ! mv -fT "$tmp" "$dst"; then
        rm -f -- "$tmp"; return 1
    fi
}
ARMED=1
finish(){
    local rc=$?
    trap - EXIT INT TERM
    if ((ARMED)); then
        set +e
        local ok=1
        for root in "$W" "$D"; do
            for f in "${FILES[@]}"; do
                replace "$BACKUP$root/$f" "$root/$f" || ok=0
            done
        done
        echo "V1064_IMPORT_DEPLOY_ROLLBACK=$ok BACKUP=$BACKUP"
        rc=1
    fi
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
for root in "$W" "$D"; do
    for f in "${FILES[@]}"; do
        replace "$BACKUP/new/$f" "$root/$f"
        cmp -s "$BACKUP/new/$f" "$root/$f"
    done
    PYTHONPATH="$root/deploy/rakurs:$root/tests:$W/packages" /usr/bin/python3 -B -S -c         'import rakurs_import_replay as r; assert r.retro.LIMIT_SECONDS==600 and r.retro.V1062_LIMIT_SECONDS==900 and r.V1064_POLICY=="historical_firmware_equivalent_v1064"'
done
[[ "$(identity)" == "$BEFORE" ]]
ARMED=0
echo "V1064_WEB_IMPORT_DEPLOY=PASS BACKUP=$BACKUP MYSQL_WRITES=0 SERVICE_RESTARTS=0"
