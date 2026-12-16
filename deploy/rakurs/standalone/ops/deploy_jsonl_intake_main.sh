#!/usr/bin/env bash
# Dedicated JSONL intake release; no measurement writes, grants or replay.
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 SYSTEMD_PAGER=cat
[[ $EUID == 0 && $# -ge 3 ]]
MODE=$1 TARGET=$2 OPERATOR=$3
shift 3
[[ "$MODE" == --plan || "$MODE" == --apply ]]
[[ "$TARGET" =~ ^[0-9a-f]{40}$ && "$OPERATOR" == ivital ]]
BASE=f879e80aa321bc387f020118d09741377076a299
REPO=/home/ivital/deye-monitoring-src
PREFIX=deploy/rakurs/standalone
WEB=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
UNIT=rakurs-standalone.service
DOMAIN=rakurs.zakryttya.org.ua
DROP=/etc/systemd/system/rakurs-standalone.service.d/95-jsonl-intake.conf
INBOX=/var/lib/rakurs-jsonl-inbox
NEW=$WEB/jsonl_intake.py
ASSETS=(app.js app-stable-20261124.js app-parallel-twin-20261125.js rakurs-system-routes.js rakurs-mobile-nav-20261126.js)
UNITS=(rakurs-poller.service rakurs-decoder.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer nginx.service)
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
fail(){ echo "BLOCKER=$*" >&2; exit 1; }
gituser cat-file -e "$TARGET^{commit}"
gituser merge-base --is-ancestor "$BASE" "$TARGET" || fail BASE_NOT_ANCESTOR
if [[ "$MODE" == --apply ]]; then
    [[ $# == 2 && "$1" =~ ^[0-9]+$ && "$2" =~ ^[0-9]+$ && "$1" != "$2" ]] || fail CI_RUN_IDS_REQUIRED
    [[ "$(gituser rev-parse origin/main)" == "$TARGET" ]] || fail NOT_PINNED_MAIN
    [[ "$(gituser branch --show-current)" == main && -z "$(gituser status --porcelain)" ]] || fail CHECKOUT_NOT_CLEAN_MAIN
    [[ "$(gituser rev-parse HEAD)" == "$TARGET" ]] || fail CHECKOUT_NOT_AT_TARGET
    for run in "$1" "$2"; do
        if [[ "$run" == "$1" ]]; then name="RAKURS release gate"; else name="RAKURS infrastructure and protocol"; fi
        result=$(runuser -u "$OPERATOR" -- gh run view "$run" --repo Ivital/ha-solarman \
            --json workflowName,headSha,headBranch,event,status,conclusion \
            --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
        [[ "$result" == "$name|$TARGET|main|push|completed|success" ]] || fail CI_GATE
    done
    [[ -d /run/lock/rakurs-release && ! -L /run/lock/rakurs-release ]] || fail RELEASE_LOCK_DIRECTORY
    exec 9>/run/lock/rakurs-release/deploy.lock
    flock -n 9 || fail RELEASE_BUSY
else
    [[ $# == 0 ]]
fi
while IFS= read -r path; do
    case "$path" in
        "$PREFIX/app.py"|"$PREFIX/jsonl_intake.py"|"$PREFIX/templates/index.html"|\
        "$PREFIX/audit_unified_mysql_readonly.sh"|"$PREFIX/release_manifest.txt"|\
        tests/test_rakurs_mobile_nav.js|tests/test_rakurs_standalone.py|\
        "$PREFIX/nginx-standalone.conf"|"$PREFIX/nginx-standalone-static.conf"|\
        "$PREFIX/rakurs-standalone.service"|"$PREFIX/ops/deploy_jsonl_intake_main.sh"|\
        "$PREFIX/ops/jsonl-intake.conf"|"$PREFIX/static/app.js"|\
        "$PREFIX/static/app-stable-20261124.js"|"$PREFIX/static/app-parallel-twin-20261125.js"|\
        "$PREFIX/static/rakurs-system-routes.js"|"$PREFIX/static/rakurs-mobile-nav-20261126.js"|\
        docs/RAKURS_JSONL*|tests/*rakurs_jsonl*) ;;
        *) fail "UNRELATED_CHANGE=$path" ;;
    esac
done < <(gituser diff --name-only "$BASE" "$TARGET")
WORK=$(mktemp -d)
BACKUP=
ARMED=0
PATHS=()
declare -A SOURCE GROUP COUNT FIRST OWNER PERM
https(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -sS "$@"; }
status(){ https -o /dev/null -w '%{http_code}' "https://$DOMAIN$1"; }
identity(){ systemctl show "${UNITS[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
ready(){
    for i in {1..15}; do
        if systemctl is-active --quiet "$UNIT" && [[ "$(status /api/v1/status || true)" == 401 ]]; then return 0; fi
        sleep 1
    done
    return 1
}
verify(){
    local version=$1 dst key inode
    local -A seen=() reverse=()
    for dst in "${PATHS[@]}"; do
        [[ -f "$dst" && ! -L "$dst" && "$(realpath "$dst")" == "$dst" ]] || return 1
        cmp "$WORK/$version/${SOURCE[$dst]}" "$dst" || return 1
        [[ "$(stat -c '%u:%g' "$dst")" == "${OWNER[$dst]}" && "$(stat -c %a "$dst")" == "${PERM[$dst]}" ]] || return 1
        key=${GROUP[$dst]}; inode=$(stat -c '%d:%i' "$dst")
        [[ "$(stat -c %h "$dst")" == "${COUNT[$key]}" ]] || return 1
        if [[ -v seen[$key] ]]; then [[ "${seen[$key]}" == "$inode" ]] || return 1; else seen[$key]=$inode; fi
        if [[ -v reverse[$inode] ]]; then [[ "${reverse[$inode]}" == "$key" ]] || return 1; else reverse[$inode]=$key; fi
    done
}
verify_assets(){
    local version=$1 asset
    for asset in "${ASSETS[@]}"; do
        https -f "https://$DOMAIN/static/$asset" -o "$WORK/http" || return 1
        cmp "$WORK/$version/static/$asset" "$WORK/http" || return 1
    done
}
rollback(){
    systemctl stop "$UNIT" || return 1
    rm -f -- "$NEW" "$DROP" || return 1
    rm -f -- "${PATHS[@]}" || return 1
    tar -xpf "$BACKUP/files.tar" -C / || return 1
    verify base || return 1
    systemctl daemon-reload && nginx -t && systemctl reload nginx.service &&
        systemctl start "$UNIT" && ready && verify_assets base
}
finish(){
    rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        if rollback; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        rc=1
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM
stage(){
    local src=$1
    mkdir -p "$WORK/base/$(dirname "$src")" "$WORK/new/$(dirname "$src")"
    gituser show "$BASE:$PREFIX/$src" > "$WORK/base/$src"
    gituser show "$TARGET:$PREFIX/$src" > "$WORK/new/$src"
}
add_path(){
    local src=$1 dst=$2 key
    [[ -f "$dst" && ! -L "$dst" && "$(realpath "$dst")" == "$dst" ]] || fail "UNSAFE_PATH=$dst"
    cmp "$WORK/base/$src" "$dst" || fail "BASELINE_MISMATCH=$dst"
    PATHS+=("$dst"); SOURCE[$dst]=$src
    key=$(stat -c '%d:%i' "$dst"); GROUP[$dst]=$key
    COUNT[$key]=$(( ${COUNT[$key]:-0} + 1 ))
    OWNER[$dst]=$(stat -c '%u:%g' "$dst"); PERM[$dst]=$(stat -c %a "$dst")
    if [[ -v FIRST[$key] ]]; then
        cmp "$WORK/new/$src" "$WORK/new/${SOURCE[${FIRST[$key]}]}" || fail HARDLINK_CONTENT_MISMATCH
    else FIRST[$key]=$dst; fi
    echo "BASELINE_MATCH=$dst"
}
for src in app.py templates/index.html; do stage "$src"; add_path "$src" "$WEB/$src"; done
for asset in "${ASSETS[@]}"; do
    stage "static/$asset"
    node --check "$WORK/new/static/$asset"
    add_path "static/$asset" "$WEB/static/$asset"
    add_path "static/$asset" "$PUBLIC/$asset"
done
for asset in app.js app-stable-20261124.js; do
    cmp "$WORK/new/static/$asset" "$WORK/new/static/app-parallel-twin-20261125.js"
done
# Resolve sites-enabled symlink, only replace exact reviewed baseline bytes.
NGINX=$(realpath -e /etc/nginx/sites-enabled/rakurs-https.conf)
[[ "$NGINX" == /etc/nginx/sites-available/* || "$NGINX" == /etc/nginx/sites-enabled/rakurs-https.conf ]] || fail NGINX_PATH
VARIANT=
for variant in nginx-standalone-static.conf nginx-standalone.conf; do
    stage "$variant"
    if cmp -s "$WORK/base/$variant" "$NGINX"; then VARIANT=$variant; break; fi
done
if [[ -z "$VARIANT" ]]; then
    echo "NGINX_LIVE_BLOB=$(gituser hash-object --stdin < "$NGINX")"
    echo "NGINX_STATIC_BASE_BLOB=$(gituser rev-parse "$BASE:$PREFIX/nginx-standalone-static.conf")"
    echo "NGINX_PLAIN_BASE_BLOB=$(gituser rev-parse "$BASE:$PREFIX/nginx-standalone.conf")"
    fail NGINX_CUSTOM_BASELINE_REQUIRES_REVIEW
fi
add_path "$VARIANT" "$NGINX"
echo "NGINX_VARIANT=$VARIANT"
[[ ! -e "$NEW" && ! -L "$NEW" && ! -e "$DROP" && ! -L "$DROP" ]] || fail NEW_PATH_ALREADY_EXISTS
[[ -d "$(dirname "$DROP")" && ! -L "$(dirname "$DROP")" ]] || fail DROPIN_DIRECTORY
[[ "$(systemctl show "$UNIT" -p User --value)" == rakurs && "$(systemctl show "$UNIT" -p Group --value)" == rakurs ]] || fail SERVICE_ACCOUNT
[[ "$(systemctl show "$UNIT" -p ProtectSystem --value)" == strict ]] || fail SERVICE_HARDENING
[[ -z "$(systemctl show "$UNIT" -p StateDirectory --value)" ]] || fail EXISTING_STATE_DIRECTORY
[[ ! -e "$INBOX" && ! -L "$INBOX" ]] || fail EXISTING_INBOX_REQUIRES_REVIEW
gituser show "$TARGET:$PREFIX/jsonl_intake.py" > "$WORK/new/jsonl_intake.py"
gituser show "$TARGET:$PREFIX/ops/jsonl-intake.conf" > "$WORK/new/jsonl-intake.conf"
for src in app.py jsonl_intake.py; do
    /var/lib/rakurs/.venv/bin/python -B -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/new/$src"
done
verify base || fail BASELINE_OR_HARDLINK_MISMATCH
for service in "$UNIT" "${UNITS[@]}"; do systemctl is-active --quiet "$service" || fail "INACTIVE=$service"; done
nginx -t
[[ "$(status /api/v1/status)" == 401 ]] || fail ANONYMOUS_STATUS
verify_assets base || fail HTTPS_BASELINE
echo PLAN=PASS
if [[ "$MODE" == --plan ]]; then
    echo LIVE_FILES_CHANGED=0
    echo SERVICE_RESTARTS=0
    echo MYSQL_WRITES=0
    exit 0
fi
BEFORE=$(identity)
BACKUP=$(mktemp -d /var/backups/rakurs-jsonl.XXXXXXXX)
relative=()
for dst in "${PATHS[@]}"; do relative+=("${dst#/}"); done
tar -cpf "$BACKUP/files.tar" -C / "${relative[@]}"
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
replace(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.jsonl-deploy.XXXXXXXX")
    install -o "$(stat -c %u "$dst")" -g "$(stat -c %g "$dst")" -m "$(stat -c %a "$dst")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
relink(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.jsonl-alias.XXXXXXXX")
    rm "$tmp"; ln "$src" "$tmp"; mv -fT "$tmp" "$dst"
}
ARMED=1
systemctl stop "$UNIT"
install -o root -g rakurs -m 0640 "$WORK/new/jsonl_intake.py" "$NEW"
install -o root -g root -m 0644 "$WORK/new/jsonl-intake.conf" "$DROP"
for dst in "${PATHS[@]}"; do
    first=${FIRST[${GROUP[$dst]}]}
    if [[ "$dst" == "$first" ]]; then replace "$WORK/new/${SOURCE[$dst]}" "$dst"
    else relink "$first" "$dst"; fi
done
verify new
cmp "$NEW" "$WORK/new/jsonl_intake.py"
cmp "$DROP" "$WORK/new/jsonl-intake.conf"
nginx -t
systemd-analyze verify "$UNIT"
systemctl daemon-reload
systemctl start "$UNIT"
ready
[[ -d "$INBOX" && ! -L "$INBOX" && "$(stat -c '%U:%G:%a' "$INBOX")" == rakurs:rakurs:700 ]] || fail INBOX_PERMISSIONS
systemctl reload nginx.service
verify_assets new
for route in /api/v1/status /api/v1/jsonl-intake /api/v1/jsonl-intake/schema; do
    [[ "$(status "$route")" == 401 ]] || fail "ANONYMOUS_DENIAL=$route"
done
[[ "$(identity)" == "$BEFORE" ]] || fail UNRELATED_SERVICE_IDENTITY_CHANGED
ARMED=0
echo DEPLOY_FILES_AND_ANONYMOUS_CHECK=PASS
echo AUTHENTICATED_BROWSER_ACCEPTANCE=PENDING
echo MYSQL_WRITES=0
echo "BACKUP=$BACKUP"
