#!/usr/bin/env bash
# Narrow Site Rollup release. No web, collector, decoder or primary archive changes.
set -Eeuo pipefail
umask 077
BASE=908d7534f480df7dc15c5c53b13dc1230d21c1fb
PAYLOAD=c95df525a1270bb1686da934ef128d9482d73b30
PREFIX=deploy/rakurs/standalone
HELPER=$PREFIX/ops/deploy_import_site_rollup_main.sh
FILES=(site_history.py site_rollup_store.py site_rollup_refresh.py)

if [[ "${1:-}" != --root ]]; then
    REV=${1:?green origin/main SHA}
    RELEASE=${2:?release gate run}
    INFRA=${3:?infrastructure run}
    [[ $# == 3 && "$REV" =~ ^[a-f0-9]{40}$ && "$RELEASE" =~ ^[0-9]+$ && "$INFRA" =~ ^[0-9]+$ && "$RELEASE" != "$INFRA" ]]
    git fetch origin main
    test "$(git rev-parse origin/main)" = "$REV"
    git merge-base --is-ancestor "$PAYLOAD" "$REV"
    for f in "${FILES[@]}"; do
        test "$(git rev-parse "$REV:$PREFIX/$f")" = "$(git rev-parse "$PAYLOAD:$PREFIX/$f")"
    done
    for run in "$RELEASE" "$INFRA"; do
        name="RAKURS infrastructure and protocol"
        [[ "$run" != "$RELEASE" ]] || name="RAKURS release gate"
        result=$(gh run view "$run" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
        echo "$run: $result"
        test "$result" = "$name|$REV|main|push|completed|success"
    done
    echo CI_GATE=PASS
    tmp=$(mktemp)
    trap 'rm -f -- "$tmp"' EXIT
    git show "$REV:$HELPER" > "$tmp"
    bash -n "$tmp"
    sudo -v
    sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$PWD" "$(id -un)" "$REV" < "$tmp"
    exit
fi

[[ $EUID == 0 && $# == 4 ]]
REPO=$2
OPERATOR=$3
REV=$4
ROOT=/opt/rakurs-site-rollup
RUNTIME=$ROOT/deploy/rakurs/standalone
UNIT=rakurs-site-rollup.service
TIMER=rakurs-site-rollup.timer
DROP_DIR=/etc/systemd/system/$UNIT.d
DROP=$DROP_DIR/99-rakurs-import-rollup.conf
WORK=$(mktemp -d /run/rakurs-site-release.XXXXXXXX)
BACKUP=
ARMED=0
TIMER_PAUSED=0
CREATED_DROP_DIR=0
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
identity(){ systemctl show rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
replace(){
    local src=$1 dst=$2 temp
    temp=$(mktemp "$(dirname "$dst")/.rakurs-release.XXXXXXXX")
    cp -a -- "$dst" "$temp"
    cat "$src" > "$temp"
    mv -fT -- "$temp" "$dst"
}
restore(){
    local f
    for f in "${FILES[@]}"; do replace "$BACKUP/$f" "$RUNTIME/$f" || return 1; done
    rm -f -- "$DROP" || return 1
    if ((CREATED_DROP_DIR)); then rmdir "$DROP_DIR" || return 1; fi
    systemctl daemon-reload || return 1
    for f in "${FILES[@]}"; do cmp "$BACKUP/$f" "$RUNTIME/$f" || return 1; done
    test "$(systemctl show "$UNIT" -p TimeoutStartUSec --value)" = "1min 40s"
}
finish(){
    local rc=$?
    trap - EXIT INT TERM
    set +e
    if ((ARMED)); then
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; rc=1; TIMER_PAUSED=0; fi
    fi
    if ((TIMER_PAUSED)); then systemctl start "$TIMER" || rc=1; fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
test "$(gituser rev-parse origin/main)" = "$REV"
gituser merge-base --is-ancestor "$PAYLOAD" "$REV"
test "$(systemctl show "$UNIT" -p WorkingDirectory --value)" = "$ROOT"
test "$(systemctl show "$UNIT" -p Type --value)" = oneshot
test "$(systemctl show "$UNIT" -p TimeoutStartUSec --value)" = "1min 40s"
[[ "$(systemctl show "$UNIT" -p ExecStart --value)" == *"standalone.site_rollup_refresh --recent --apply"* ]]
systemctl is-active --quiet "$TIMER"
test ! -e "$DROP" && test ! -L "$DROP"
test ! -L "$DROP_DIR"
for f in "${FILES[@]}"; do
    test -f "$RUNTIME/$f" && test ! -L "$RUNTIME/$f"
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base-$f"
    if ! cmp -s "$WORK/base-$f" "$RUNTIME/$f"; then
        echo "BASELINE_MISMATCH=$f"
        sha256sum "$WORK/base-$f" "$RUNTIME/$f"
        exit 1
    fi
    gituser show "$REV:$PREFIX/$f" > "$WORK/$f"
    test "$(gituser rev-parse "$REV:$PREFIX/$f")" = "$(gituser rev-parse "$PAYLOAD:$PREFIX/$f")"
done
python3 -m py_compile "$WORK/"*.py
BEFORE=$(identity)
echo WORKER_BASELINE=PASS
systemctl stop "$TIMER"
TIMER_PAUSED=1
for i in {1..115}; do
    state=$(systemctl show "$UNIT" -p ActiveState --value)
    [[ "$state" != inactive ]] || break
    [[ "$state" != failed ]] || exit 1
    sleep 1
done
test "$(systemctl show "$UNIT" -p ActiveState --value)" = inactive
test "$(systemctl show "$UNIT" -p Result --value)" = success
BACKUP=$(mktemp -d /var/backups/rakurs-import-site-rollup.XXXXXXXX)
for f in "${FILES[@]}"; do cp -a -- "$RUNTIME/$f" "$BACKUP/$f"; cmp "$BACKUP/$f" "$RUNTIME/$f"; done
echo "BACKUP=$BACKUP"
ARMED=1
for f in "${FILES[@]}"; do replace "$WORK/$f" "$RUNTIME/$f"; cmp "$WORK/$f" "$RUNTIME/$f"; done
if [[ ! -d "$DROP_DIR" ]]; then install -d -m 0755 "$DROP_DIR"; CREATED_DROP_DIR=1; fi
printf '[Service]\nTimeoutStartSec=180s\n' > "$WORK/drop.conf"
install -o root -g root -m 0644 "$WORK/drop.conf" "$DROP"
systemctl daemon-reload
test "$(systemctl show "$UNIT" -p TimeoutStartUSec --value)" = "3min"
rollup(){
    sudo -n systemd-run --quiet --wait --pipe --collect --uid=rakurs-rollup \
        --working-directory="$ROOT" -p UMask=0077 -p NoNewPrivileges=yes \
        -p ProtectSystem=strict -p PrivateTmp=yes -p RuntimeMaxSec=90 \
        --setenv="PYTHONPATH=$ROOT/deploy/rakurs:/opt/rakurs-rollup/packages" \
        /usr/bin/python3 -B -S -m standalone.site_rollup_refresh "$@"
}
# Recheck the actual installed worker, not the temporary candidate tree.
for day in 2026-12-{06..09}; do
    rollup --from "$day" --through "$day"
    echo "INSTALLED_CHECK=$day PASS"
done
test "$BEFORE" = "$(identity)"
test "$(gituser rev-parse origin/main)" = "$REV"
ARMED=0
echo "WORKER_DEPLOY=PASS SHA=$REV"
echo "SERVICE_TIMEOUT=180s"
echo "PRIMARY_ARCHIVE_WRITES=0 WEB_RESTART=NO"
# A failure rebuilding one day must not undo the accepted deployment.
# The timer stays paused until the independent derived writes finish.
FAILED=0
for day in 2026-12-{06..08}; do
    if rollup --from "$day" --through "$day" --apply; then
        echo "SITE_REBUILD=$day PASS"
    else
        echo "SITE_REBUILD=$day FAIL"
        FAILED=$((FAILED+1))
    fi
done
systemctl start "$TIMER"
TIMER_PAUSED=0
systemctl is-active --quiet "$TIMER"
test "$BEFORE" = "$(identity)"
echo "FAILED_REBUILDS=$FAILED"
echo "RECOVERY_DIRECTORY=$BACKUP"
echo "CHECKOUT_UNCHANGED=YES"
test "$FAILED" -eq 0
echo IMPORT_SITE_ROLLUP=PASS
