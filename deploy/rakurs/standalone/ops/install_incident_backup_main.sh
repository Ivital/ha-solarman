#!/usr/bin/env bash
# Dedicated first installation of the isolated incident backup timer.
set -Eeuo pipefail
umask 077
BASE=64fc39193f85deb959ea7afa66c8d3f41e0e2090
PREFIX=deploy/rakurs/standalone/ops
HELPER=$PREFIX/install_incident_backup_main.sh
REPO=/home/ivital/deye-monitoring-src
if [[ "${1:-}" != --root ]]; then
    [[ $# == 3 && "$1" =~ ^[0-9a-f]{40}$ && "$2" =~ ^[0-9]+$ && "$3" =~ ^[0-9]+$ && "$2" != "$3" ]]
    SHA=$1 RELEASE=$2 INFRA=$3
    cd "$REPO"
    git fetch origin main
    [[ "$(git rev-parse origin/main)" == "$SHA" && "$(git rev-parse HEAD)" == "$BASE" && "$(git branch --show-current)" == main ]]
    [[ -z "$(git status --porcelain)" ]]
    git merge-base --is-ancestor "$BASE" "$SHA"
    for run in "$RELEASE" "$INFRA"; do
        name="RAKURS release gate"; [[ "$run" == "$RELEASE" ]] || name="RAKURS infrastructure and protocol"
        meta=$(gh run view "$run" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status --jq '[.workflowName,.headSha,.headBranch,.event,.status]|join("|")')
        [[ "$meta" == "$name|$SHA|main|push|"* ]]
        if [[ "$meta" != *"|completed" ]]; then timeout 1200 gh run watch "$run" --repo Ivital/ha-solarman --exit-status; fi
        result=$(gh run view "$run" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
        [[ "$result" == "$name|$SHA|main|push|completed|success" ]]
    done
    echo CI_GATE=PASS
    tmp=$(mktemp)
    trap 'rm -f "$tmp"' EXIT
    git show "$SHA:$HELPER" > "$tmp"
    bash -n "$tmp"
    sudo -v
    sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$SHA" "$(id -un)" < "$tmp"
    git merge --ff-only "$SHA"
    echo INCIDENT_BACKUP_INSTALL=PASS
    exit
fi
[[ $EUID == 0 && $# == 3 ]]
SHA=$2 OPERATOR=$3
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
[[ "$(gituser rev-parse origin/main)" == "$SHA" && "$(gituser rev-parse HEAD)" == "$BASE" ]]
# Permit only the backup package, documentation and its tests.
while IFS= read -r path; do
    case "$path" in
        "$HELPER"|"$PREFIX/backup_operational_incidents.py"|"$PREFIX/systemd/rakurs-incident-backup.service"|"$PREFIX/systemd/rakurs-incident-backup.timer"|"$PREFIX/README.md"|docs/*|tests/test_rakurs_v166_incident_backup.py) ;;
        *) echo "OUT_OF_SCOPE=$path"; exit 1 ;;
    esac
done < <(gituser diff --name-only "$BASE" "$SHA")
WORK=$(mktemp -d)
DEST=/var/backups/rakurs-incidents
SCRIPT=/opt/rakurs/incident-backup/backup_operational_incidents.py
SERVICE=/etc/systemd/system/rakurs-incident-backup.service
TIMER=/etc/systemd/system/rakurs-incident-backup.timer
UNITS=(rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service rakurs-alert-monitor.timer rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer)
identity(){ systemctl show "${UNITS[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
armed=0
finish(){
    rc=$?
    trap - EXIT
    set +e
    if [[ "$armed" == 1 ]]; then
        systemctl disable --now rakurs-incident-backup.timer
        systemctl stop rakurs-incident-backup.service
        rm -f -- "$SCRIPT" "$SERVICE" "$TIMER"
        systemctl daemon-reload
        echo BACKUP_INSTALL_ROLLBACK=ATTEMPTED
        # Preserve any backup files; never remove the backup directory.
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
for target in "$SCRIPT" "$SERVICE" "$TIMER"; do
    [[ ! -e "$target" && ! -L "$target" ]] || { echo "ALREADY_EXISTS=$target"; exit 1; }
done
[[ -f /var/lib/rakurs-alerts/incidents.sqlite3 && ! -L /var/lib/rakurs-alerts/incidents.sqlite3 ]]
for service in "${UNITS[@]}"; do systemctl is-active --quiet "$service"; done
before=$(identity)
for f in backup_operational_incidents.py systemd/rakurs-incident-backup.service systemd/rakurs-incident-backup.timer; do
    [[ "$(gituser ls-tree "$SHA" -- "$PREFIX/$f" | cut -d' ' -f1)" == 100644 ]]
    gituser show "$SHA:$PREFIX/$f" > "$WORK/${f##*/}"
done
/usr/bin/python3 -c 'import sys; compile(open(sys.argv[1],"rb").read(),sys.argv[1],"exec")' "$WORK/backup_operational_incidents.py"
[[ ! -L "$DEST" ]]
if [[ ! -e "$DEST" ]]; then install -d -o rakurs -g rakurs -m 0700 "$DEST"; fi
[[ -d "$DEST" && "$(stat -c '%U:%G:%a' "$DEST")" == rakurs:rakurs:700 ]]
[[ ! -L /opt/rakurs/incident-backup ]]
if [[ ! -e /opt/rakurs/incident-backup ]]; then install -d -o root -g root -m 0755 /opt/rakurs/incident-backup; fi
[[ -d /opt/rakurs/incident-backup && "$(stat -c '%U:%G:%a' /opt/rakurs/incident-backup)" == root:root:755 ]]
armed=1
install -o root -g root -m 0644 "$WORK/backup_operational_incidents.py" "$SCRIPT"
install -o root -g root -m 0644 "$WORK/rakurs-incident-backup.service" "$SERVICE"
install -o root -g root -m 0644 "$WORK/rakurs-incident-backup.timer" "$TIMER"
systemd-analyze verify "$SERVICE" "$TIMER"
systemctl daemon-reload
# Verify the actual new backup file, independent of journald availability.
MARKER="$WORK/before-backup"
touch "$MARKER"
systemctl start rakurs-incident-backup.service
[[ "$(systemctl show rakurs-incident-backup.service -p Result --value)" == success ]]
/usr/bin/python3 -I -B - "$DEST" "$MARKER" "$SCRIPT" <<'VERIFY'
import sys, importlib.util, hashlib
from pathlib import Path
from contextlib import closing
directory, marker, script=map(Path,sys.argv[1:])
spec=importlib.util.spec_from_file_location("backup_check",script)
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
files=[p for p in directory.glob("incidents-*.sqlite3") if p.is_file() and not p.is_symlink() and p.stat().st_mtime_ns>=marker.stat().st_mtime_ns]
assert len(files)==1, "Expected exactly one new verified copy"
path=files[0]
with path.open("rb") as f:
    digest=hashlib.file_digest(f,"sha256").hexdigest()
assert path.stem.endswith("-"+digest[:12])
with closing(module.connect_read(path)) as db:
    info=module.inspect(db)
print("INCIDENT_BACKUP_FILE=PASS",path,"sha256="+digest,"events="+str(info["events"]))
VERIFY
systemctl enable --now rakurs-incident-backup.timer
systemctl is-active --quiet rakurs-incident-backup.timer
systemctl is-enabled --quiet rakurs-incident-backup.timer
systemctl list-timers rakurs-incident-backup.timer --no-pager
[[ "$before" == "$(identity)" ]]
echo CORE_SERVICES_UNCHANGED=PASS
echo MYSQL_WRITES=0
echo MODBUS_COMMANDS_SENT=0
armed=0
