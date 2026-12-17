#!/usr/bin/env bash
# Update guided import UI only from the exact accepted baseline; timer remains disabled.
set -Eeuo pipefail
umask 077
P=deploy/rakurs/standalone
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
    git show "$REV:$P/ops/deploy_import_guided_ui_main.sh" |
        sudo -n flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$PWD" "$(id -un)" "$REV"
    exit
fi
[[ $# == 4 && $EUID == 0 ]]
REPO=$2 OPERATOR=$3 REV=$4
BASE=7b4f0dc8bd6f628916be135712873532abb2daf7
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
[[ "$REV" =~ ^[a-f0-9]{40}$ && "$(gituser rev-parse origin/main)" == "$REV" ]]
gituser merge-base --is-ancestor "$BASE" "$REV"
gituser diff --name-only "$BASE" "$REV" | while IFS= read -r path; do
    case "$path" in "$P/templates/index.html"|"$P/static/rakurs-system-routes.js"|"$P/static/app.js"|"$P/static/app-stable-20261124.js"|"$P/static/app-parallel-twin-20261125.js"|"$P/ops/deploy_import_guided_ui_main.sh"|tests/test_rakurs_guided_import.cjs|tests/test_rakurs_guided_import.py|tests/test_rakurs_import_job_browser.py) ;; *) echo "OUT_OF_SCOPE=$path"; exit 1 ;; esac
done
WEB=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
W=/opt/rakurs-import-worker
D=/opt/rakurs-import-dispatch
UNIT=rakurs-standalone.service
SOCKET=rakurs-import-dispatch.socket
DISPATCH=rakurs-import-dispatch.service
TIMER=rakurs-import-worker.timer
WORKER=rakurs-import-worker.service
DOMAIN=rakurs.zakryttya.org.ua
CORE=(rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer)
identity(){ systemctl show "${CORE[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
https(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -sS "$@"; }
http_status(){ https -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){
    for i in {1..20}; do
        if systemctl is-active --quiet "$UNIT" && [[ "$(http_status || true)" == "$HTTP_BASE" ]]; then return 0; fi
        sleep 1
    done
    return 1
}
FILES=(templates/index.html static/rakurs-system-routes.js static/app.js static/app-stable-20261124.js static/app-parallel-twin-20261125.js)
ASSETS=(rakurs-system-routes.js app.js app-stable-20261124.js app-parallel-twin-20261125.js)
[[ -f /etc/rakurs/import_api_password && ! -L /etc/rakurs/import_api_password ]]
[[ "$(stat -c '%U:%G:%a' /etc/rakurs/import_api_password)" == rakurs:rakurs:600 ]]
for u in "$UNIT" "${CORE[@]}" "$SOCKET" "$DISPATCH"; do systemctl is-active --quiet "$u"; done
for u in "$SOCKET" "$DISPATCH" "$TIMER" "$WORKER"; do
    [[ "$(systemctl show "$u" -p LoadState --value)" == loaded ]]
    case "$u" in "$TIMER"|"$WORKER") [[ "$(systemctl show "$u" -p ActiveState --value)" == inactive ]] ;; esac
    # Static services have no [Install] section; is-enabled returns 0 for static.
    # Only disabled activation units and static service units are allowed.
    state=$(systemctl is-enabled "$u" 2>/dev/null || true)
    case "$u:$state" in
        rakurs-import-worker.service:static|rakurs-import-dispatch.service:static|rakurs-import-worker.timer:disabled|rakurs-import-dispatch.socket:disabled) ;;
        *) echo "UNEXPECTED_ENABLE_STATE=$u:$state"; exit 1 ;;
    esac
    gituser show "$REV:$P/ops/systemd/$u" | cmp -s - "/etc/systemd/system/$u"
done
# Prepared code must be the exact same release, not an older worker.
for f in import_jobs.py import_worker.py import_worker_service.py import_dispatch.py import_job_api.py; do
    for root in "$W" "$D"; do gituser show "$REV:$P/$f" | cmp -s - "$root/$P/$f"; done
done
for root in "$W" "$D"; do
    gituser show "$REV:tests/rakurs_import_replay.py" | cmp -s - "$root/tests/rakurs_import_replay.py"
done
WORK=$(mktemp -d)
BACKUP=
ARMED=0
PATHS=()
declare -A SOURCE INODE COUNT FIRST INSTALLED
BEFORE=$(identity)
DISPATCH_BEFORE=$(systemctl show "$SOCKET" "$DISPATCH" -p Id -p MainPID -p ActiveEnterTimestampMonotonic)
HTTP_BASE=$(http_status)
[[ "$HTTP_BASE" == 303 || "$HTTP_BASE" == 401 ]]
[[ "$(https -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/import-jobs")" == "$HTTP_BASE" ]]
verify_http(){
    local ver=$1 f
    for f in "${ASSETS[@]}"; do
        https -f "https://$DOMAIN/static/$f" -o "$WORK/http" || return 1
        cmp "$WORK/$ver/static/$f" "$WORK/http" || return 1
    done
}
verify_files(){
    local ver=$1 dst key actual
    local -A seen=() groups=()
    for dst in "${PATHS[@]}"; do
        [[ -f "/$dst" && ! -L "/$dst" ]] || return 1
        cmp "$WORK/$ver/${SOURCE[$dst]}" "/$dst" || return 1
        key=${INODE[$dst]}; actual=$(stat -c '%d:%i' "/$dst")
        if [[ -v groups[$key] ]]; then [[ "${groups[$key]}" == "$actual" ]] || return 1; else groups[$key]=$actual; fi
        if [[ -v seen[$actual] ]]; then [[ "${seen[$actual]}" == "$key" ]] || return 1; else seen[$actual]=$key; fi
        [[ "$(stat -c %h "/$dst")" == "${COUNT[$key]}" ]] || return 1
    done
}
rollback(){
    systemctl stop "$UNIT" || return 1
    rm -f -- "${PATHS[@]/#//}" || return 1
    tar -xpf "$BACKUP/files.tar" -C / || return 1
    verify_files base || return 1
    systemctl start "$UNIT" && ready && verify_http base &&
        [[ "$(https -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/import-jobs")" == "$HTTP_BASE" ]]
}
finish(){
    local rc=$?
    trap - EXIT INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        if rollback; then echo IMPORT_UI_ROLLBACK=PASS; else echo "IMPORT_UI_ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        rc=1
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")"
    [[ "$(gituser ls-tree "$REV" -- "$P/$f" | cut -d' ' -f1)" == 100644 ]]
    gituser show "$REV:$P/$f" > "$WORK/new/$f"
    if [[ "$f" == *.js ]]; then node --check "$WORK/new/$f"; fi
    gituser show "$BASE:$P/$f" > "$WORK/base/$f"
    dst="${WEB#/}/$f"; PATHS+=("$dst"); SOURCE[$dst]=$f
    if [[ "$f" == static/* ]]; then
        dst="${PUBLIC#/}/${f#static/}"; PATHS+=("$dst"); SOURCE[$dst]=$f
    fi
done
# Match the already deployed Grid backend and import API, not an older app.
for f in app.py import_job_api.py archive_integrity.py common_load_profile.py jsonl_intake.py file_import.py; do
    [[ -f "$WEB/$f" && ! -L "$WEB/$f" ]]
    gituser show "$BASE:$P/$f" | cmp -s - "$WEB/$f" || { echo "BACKEND_BASELINE_MISMATCH=$f"; exit 1; }
    gituser show "$REV:$P/$f" | cmp -s - "$WEB/$f" || { echo "BACKEND_RELEASE_MISMATCH=$f"; exit 1; }
    echo "BACKEND_MATCH=$f"
done
for dst in "${PATHS[@]}"; do
    [[ -f "/$dst" && ! -L "/$dst" && "$(realpath "/$dst")" == "/$dst" ]]
    cmp "$WORK/base/${SOURCE[$dst]}" "/$dst" || { echo "UI_BASELINE_MISMATCH=$dst"; exit 1; }
    key=$(stat -c '%d:%i' "/$dst")
    INODE[$dst]=$key
    COUNT[$key]=$(( ${COUNT[$key]:-0} + 1 ))
    if [[ -v FIRST[$key] ]]; then cmp "$WORK/new/${SOURCE[$dst]}" "$WORK/new/${SOURCE[${FIRST[$key]}]}"; else FIRST[$key]=$dst; fi
done
verify_files base
verify_http base
for f in app.js app-stable-20261124.js; do cmp "$WORK/new/static/$f" "$WORK/new/static/app-parallel-twin-20261125.js"; done
BACKUP=$(mktemp -d /var/backups/rakurs-import-ui.XXXXXXXX)
tar -cpf "$BACKUP/files.tar" -C / "${PATHS[@]}"
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
# Smoke test the already running dispatcher; do not start or stop its units.
runuser -u rakurs-import-worker -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
    PYTHONPATH="$W/deploy/rakurs:$W/packages" \
    /usr/bin/python3 -B -S -c 'from standalone.import_worker_service import Backend; Backend().ready()'
systemctl is-active --quiet "$SOCKET"
systemctl is-active --quiet "$DISPATCH"
echo IMPORT_DISPATCH_READY=PASS
ARMED=1
systemctl stop "$UNIT"
for dst in "${PATHS[@]}"; do
    key=${INODE[$dst]}
    tmp=$(mktemp "$(dirname "/$dst")/.import.XXXXXXXX")
    if [[ -v INSTALLED[$key] ]]; then
        rm "$tmp"; ln "/${INSTALLED[$key]}" "$tmp"
    else
        install -o "$(stat -c %u "/$dst")" -g "$(stat -c %g "/$dst")" -m "$(stat -c %a "/$dst")" "$WORK/new/${SOURCE[$dst]}" "$tmp"
        INSTALLED[$key]=$dst
    fi
    mv -fT "$tmp" "/$dst"
done
verify_files new
systemctl start "$UNIT"
ready
verify_http new
[[ "$(https -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/import-jobs")" == "$HTTP_BASE" ]]
[[ "$(identity)" == "$BEFORE" ]]
[[ "$(systemctl show "$SOCKET" "$DISPATCH" -p Id -p MainPID -p ActiveEnterTimestampMonotonic)" == "$DISPATCH_BEFORE" ]]
[[ "$(systemctl show "$TIMER" -p ActiveState --value)" == inactive ]]
[[ "$(systemctl show "$WORKER" -p ActiveState --value)" == inactive ]]
[[ "$(systemctl is-enabled "$TIMER" 2>/dev/null || true)" == disabled ]]
ARMED=0
echo IMPORT_GUIDED_UI_DEPLOY=PASS
echo IMPORT_TIMER_ENABLED=NO ARCHIVE_WRITES=0
