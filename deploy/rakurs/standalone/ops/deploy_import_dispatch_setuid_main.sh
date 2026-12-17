#!/usr/bin/env bash
# Correct dispatcher UID transition under systemd; no queue or archive changes.
set -Eeuo pipefail
umask 077
P=deploy/rakurs/standalone
HELPER=$P/ops/deploy_import_dispatch_setuid_main.sh
BASE=efe266dd3e9ac4998822a3349ed7b686494d33d9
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
    git show "$REV:$HELPER" |
        sudo -n flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$PWD" "$(id -un)" "$REV"
    exit
fi
[[ $# == 4 && $EUID == 0 ]]
REPO=$2 OPERATOR=$3 REV=$4
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
[[ "$REV" =~ ^[a-f0-9]{40}$ && "$(gituser rev-parse origin/main)" == "$REV" ]]
gituser merge-base --is-ancestor "$BASE" "$REV"
W=/opt/rakurs-import-worker
D=/opt/rakurs-import-dispatch
F=$P/import_dispatch.py
UNIT=rakurs-import-dispatch.service
SOCKET=rakurs-import-dispatch.socket
TIMER=rakurs-import-worker.timer
WORKER=rakurs-import-worker.service
CORE=(rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer "$SOCKET")
identity(){ systemctl show "${CORE[@]}" -p Id -p MainPID -p ActiveEnterTimestampMonotonic; }
for u in "${CORE[@]}" "$UNIT"; do systemctl is-active --quiet "$u"; done
[[ "$(systemctl is-enabled "$TIMER" 2>/dev/null || true)" == disabled ]]
[[ "$(systemctl show "$TIMER" -p ActiveState --value)" == inactive ]]
[[ "$(systemctl show "$WORKER" -p ActiveState --value)" == inactive ]]
[[ "$(systemctl show rakurs-import-derived.service -p ActiveState --value)" =~ ^(inactive|failed)$ ]]
[[ -f /run/rakurs-import-worker/executor.lock && ! -L /run/rakurs-import-worker/executor.lock ]]
exec 9</run/rakurs-import-worker/executor.lock
flock -n 9
for root in "$W" "$D"; do
    [[ "$(realpath "$root/$F")" == "$root/$F" && "$(stat -c '%U:%G:%a:%h' "$root/$F")" == root:root:644:1 ]]
    gituser show "$BASE:$F" | cmp -s - "$root/$F"
done
for u in "$UNIT" "$SOCKET" "$TIMER" "$WORKER"; do
    gituser show "$BASE:$P/ops/systemd/$u" | cmp -s - "/etc/systemd/system/$u"
done
[[ "$(systemctl show "$UNIT" -p DropInPaths --value)" == "" ]]
[[ "$(systemctl show "$UNIT" -p NeedDaemonReload --value)" == no ]]
UNITFILE=/etc/systemd/system/$UNIT
[[ "$(realpath "$UNITFILE")" == "$UNITFILE" && "$(stat -c '%U:%G:%a:%h' "$UNITFILE")" == root:root:644:1 ]]
gituser diff --name-only "$BASE" "$REV" | while IFS= read -r path; do
    case "$path" in "$F"|"$HELPER"|"$P/ops/systemd/$UNIT"|tests/test_rakurs_import_dispatch.py) ;; *) echo "OUT_OF_SCOPE=$path"; exit 1 ;; esac
done
BACKUP=$(mktemp -d /var/backups/rakurs-import-dispatch.XXXXXXXX)
cp -a "$W/$F" "$BACKUP/worker.py"
cp -a "$D/$F" "$BACKUP/dispatch.py"
cp -a "$UNITFILE" "$BACKUP/old.service"
gituser show "$REV:$F" > "$BACKUP/new.py"
gituser show "$REV:$P/ops/systemd/$UNIT" > "$BACKUP/new.service"
/usr/bin/python3 -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$BACKUP/new.py"
BEFORE=$(identity)
ARMED=0
replace(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.dispatch.XXXXXXXX") || return 1
    if ! install -o root -g root -m 0644 "$src" "$tmp" || ! mv -fT "$tmp" "$dst"; then rm -f "$tmp"; return 1; fi
}
ready(){
    runuser -u rakurs-import-worker -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
        PYTHONPATH="$W/deploy/rakurs:$W/packages" /usr/bin/python3 -B -S -c 'from standalone.import_worker_service import Backend; Backend().ready()' || return 1
    systemctl is-active --quiet "$UNIT"
}
rollback(){
    systemctl stop "$UNIT" || return 1
    replace "$BACKUP/worker.py" "$W/$F" || return 1
    replace "$BACKUP/dispatch.py" "$D/$F" || return 1
    replace "$BACKUP/old.service" "$UNITFILE" || return 1
    systemctl daemon-reload || return 1
    ready
}
finish(){
    local rc=$?
    trap - EXIT INT TERM
    set +e
    if ((ARMED)); then
        if rollback; then echo IMPORT_DISPATCH_ROLLBACK=PASS; else echo "IMPORT_DISPATCH_ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        rc=1
    fi
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo "BACKUP=$BACKUP"
ARMED=1
systemctl stop "$UNIT"
replace "$BACKUP/new.py" "$W/$F"
replace "$BACKUP/new.py" "$D/$F"
replace "$BACKUP/new.service" "$UNITFILE"
cmp -s "$BACKUP/new.service" "$UNITFILE"
systemctl daemon-reload
cmp -s "$BACKUP/new.py" "$W/$F"
cmp -s "$BACKUP/new.py" "$D/$F"
ready
PID=$(systemctl show "$UNIT" -p MainPID --value)
/usr/bin/python3 - "$PID" <<'PY'
import sys
from pathlib import Path
pid = int(sys.argv[1])
assert pid > 1
status = dict(line.split(":",1) for line in Path(f"/proc/{pid}/status").read_text().splitlines() if ":" in line)
assert status["Uid"].split() == ["0"]*4
assert status["Gid"].split() == ["0"]*4
for key in ("CapPrm","CapEff"):
    assert int(status[key],16) & 0xc0 == 0xc0, key
assert int(status["CapAmb"],16) == 0
assert status["NoNewPrivs"].strip() == "1"
print("DISPATCH_CAP_SETUID_SETGID=PASS")
print("DISPATCH_CHILD_UID_PROBES=PASS")
PY
[[ "$(identity)" == "$BEFORE" ]]
[[ "$(systemctl show "$TIMER" -p ActiveState --value)" == inactive ]]
[[ "$(systemctl is-enabled "$TIMER" 2>/dev/null || true)" == disabled ]]
[[ "$(systemctl show "$WORKER" -p ActiveState --value)" == inactive ]]
ARMED=0
echo IMPORT_DISPATCH_SETUID_DEPLOY=PASS
echo IMPORT_TIMER_ENABLED=NO ARCHIVE_WRITES=0
