#!/usr/bin/env bash
# Only existing, explicitly listed web files; shared workers/new files need a separate reviewed deployment.
set -Eeuo pipefail
umask 077
PREFIX=deploy/rakurs/standalone
HELPER=$PREFIX/ops/deploy_v166_web_main.sh
MANIFEST=$PREFIX/ops/web-release.txt
sha_ok(){ [[ "$1" =~ ^[0-9a-f]{40}$ ]]; }

load_plan(){
    local target=$1 entry change
    local -a plan changed
    mapfile -t plan < <(gituser show "$target:$MANIFEST")
    [[ "${#plan[@]}" -ge 2 && "${plan[0]}" == base=* ]]
    BASE=${plan[0]#base=}
    sha_ok "$BASE"
    gituser merge-base --is-ancestor "$BASE" "$target"
    FILES=("${plan[@]:1}")
    for entry in "${FILES[@]}"; do
        case "$entry" in
            app.py|common_load_profile.py|paired_snapshot.py|battery_planning.py|pv_forecast.py|pv_topology_forecast.py|templates/index.html) ;;
            static/*)
                [[ "$entry" =~ ^static/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(js|css)$ ]] ;;
            *) echo "UNSUPPORTED_WEB_FILE=$entry"; exit 1 ;;
        esac
        # Existing regular source files only, not additions, removals or renames.
        [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'M\t'"$PREFIX/$entry" ]]
        for change in "$BASE" "$target"; do
            [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
        done
    done
    [[ "$(printf '%s\n' "${FILES[@]}" | sort -u | wc -l)" -eq "${#FILES[@]}" ]]
    mapfile -t changed < <(gituser diff --name-only "$BASE" "$target")
    for entry in "${changed[@]}"; do
        case "$entry" in
            docs/*|tests/*|"$HELPER"|"$MANIFEST"|"$PREFIX/ops/README.md") continue ;;
        esac
        [[ "$entry" == "$PREFIX/"* ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
        printf '%s\n' "${FILES[@]}" | grep -Fxq "${entry#"$PREFIX/"}" || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
    done
    # All three app aliases must be updated together.
    local a count=0
    for a in app-parallel-twin-20261125.js app.js app-stable-20261124.js; do
        if printf '%s\n' "${FILES[@]}" | grep -Fxq "static/$a"; then count=$((count+1)); fi
    done
    [[ "$count" == 0 || "$count" == 3 ]]
}

if [[ "${1:-}" != --root ]]; then
    EXPECTED=${1:?Expected green main SHA}
    RELEASE_RUN=${2:?Release gate run ID}
    INFRA_RUN=${3:?Infrastructure run ID}
    [[ $# == 3 && "$RELEASE_RUN" =~ ^[0-9]+$ && "$INFRA_RUN" =~ ^[0-9]+$ && "$RELEASE_RUN" != "$INFRA_RUN" ]]
    sha_ok "$EXPECTED"
    cd /home/ivital/deye-monitoring-src
    REPO=$PWD OPERATOR=$(id -un)
    REPORT="$HOME/RAKURS-V166-WEB-$(date +%Y%m%d-%H%M%S).log"
    TEMP=$(mktemp)
    exec > >(tee -a "$REPORT") 2>&1
    trap 'rc=$?; rm -f -- "$TEMP"; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
    gituser(){ git -C "$REPO" "$@"; }
    git fetch origin main
    test "$(git rev-parse origin/main)" = "$EXPECTED"
    test "$(git branch --show-current)" = main
    test -z "$(git status --porcelain)"
    load_plan "$EXPECTED"
    case "$(git rev-parse HEAD)" in "$BASE"|"$EXPECTED") ;; *) echo UNEXPECTED_LOCAL_HEAD; exit 1;; esac
    for RUN in "$RELEASE_RUN" "$INFRA_RUN"; do
        if [[ "$RUN" == "$RELEASE_RUN" ]]; then NAME="RAKURS release gate"; else NAME="RAKURS infrastructure and protocol"; fi
        META=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status --jq '[.workflowName,.headSha,.headBranch,.event,.status]|join("|")')
        [[ "$META" == "$NAME|$EXPECTED|main|push|"* ]]
        if [[ "$META" != *"|completed" ]]; then timeout 1200 gh run watch "$RUN" --repo Ivital/ha-solarman --exit-status; fi
        RESULT=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
        echo "$RUN: $RESULT"
        test "$RESULT" = "$NAME|$EXPECTED|main|push|completed|success"
    done
    echo CI_GATE=PASS
    git show "$EXPECTED:$HELPER" > "$TEMP"
    bash -n "$TEMP"
    sudo -v
    git merge --ff-only "$EXPECTED"
    sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$REPO" "$OPERATOR" "$EXPECTED" < "$TEMP"
    exit
fi

[[ $EUID == 0 && $# == 4 ]]
REPO=$2 OPERATOR=$3 EXPECTED=$4
sha_ok "$EXPECTED"
WEB=/opt/rakurs/standalone PUBLIC=/var/www/rakurs-static
DOMAIN=rakurs.zakryttya.org.ua UNIT=rakurs-standalone.service
UNITS=(rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer)
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test "$(gituser branch --show-current)" = main
load_plan "$EXPECTED"
# PV modules also belong to the opt-in forecast worker. This web-only
# release may update them only before any scheduled worker is active.
if printf '%s\n' "${FILES[@]}" | grep -Eq '^pv_(topology_)?forecast\.py
BACKUP=
ARMED=0
PATHS=() ASSETS=()
declare -A SOURCE INODE LINK_COUNT GROUP_FIRST
identity(){ systemctl show "${UNITS[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
https(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -sS "$@"; }
http_status(){ https -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){
    for i in {1..15}; do
        if systemctl is-active --quiet "$UNIT" && [[ "$(http_status || true)" == "$HTTP_BASE" ]]; then return 0; fi
        sleep 1
    done
    return 1
}
verify_http(){
    local version=$1 f
    for f in "${ASSETS[@]}"; do
        https -f "https://$DOMAIN/static/$f" -o "$WORK/http.tmp" || return 1
        cmp "$WORK/http.tmp" "$WORK/$version/static/$f" || return 1
        echo "HTTPS_MATCH=$f"
    done
}
verify_installed(){
    local version=$1 dst key actual
    local -A seen=() groups=()
    for dst in "${PATHS[@]}"; do
        cmp "$WORK/$version/${SOURCE[$dst]}" "/$dst" || return 1
        [[ ! -L "/$dst" ]] || return 1
        key=${INODE[$dst]}
        actual=$(stat -c '%d:%i' "/$dst") || return 1
        if [[ -v groups[$key] ]]; then [[ "${groups[$key]}" == "$actual" ]] || return 1; else groups[$key]=$actual; fi
        if [[ -v seen[$actual] ]]; then [[ "${seen[$actual]}" == "$key" ]] || return 1; else seen[$actual]=$key; fi
        [[ "$(stat -c %h "/$dst")" == "${LINK_COUNT[$key]}" ]] || return 1
    done
}
restore(){
    systemctl stop "$UNIT" &&
        rm -f -- "${PATHS[@]/#//}" &&
        tar -xpf "$BACKUP/files.tar" -C / &&
        verify_installed base &&
        systemctl start "$UNIT" && ready && verify_http base
}
finish(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        rc=1
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM

for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")"
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
    dst="${WEB#/}/$f"; PATHS+=("$dst"); SOURCE[$dst]=$f
    case "$f" in
        static/*)
            name=${f#static/}
            dst="${PUBLIC#/}/$name"; PATHS+=("$dst"); SOURCE[$dst]=$f
            ASSETS+=("$name")
            if [[ "$f" == *.js ]]; then node --check "$WORK/new/$f"; fi ;;
        *.py)
            /var/lib/rakurs/.venv/bin/python -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/new/$f" ;;
    esac
done
for dst in "${PATHS[@]}"; do
    [[ -f "/$dst" && ! -L "/$dst" && "$(realpath "/$dst")" == "/$dst" ]]
    cmp "$WORK/base/${SOURCE[$dst]}" "/$dst"
    key=$(stat -c '%d:%i' "/$dst")
    INODE[$dst]=$key
    LINK_COUNT[$key]=$(( ${LINK_COUNT[$key]:-0} + 1 ))
    if [[ -v GROUP_FIRST[$key] ]]; then
        cmp "$WORK/new/${SOURCE[$dst]}" "$WORK/new/${SOURCE[${GROUP_FIRST[$key]}]}"
    else GROUP_FIRST[$key]=$dst; fi
done
# Reject any link to a file outside the exact manifest, rather than break it.
verify_installed base
for f in "${ASSETS[@]}"; do
    if [[ "$f" == app.js || "$f" == app-stable-20261124.js ]]; then cmp "$WORK/new/static/$f" "$WORK/new/static/app-parallel-twin-20261125.js"; fi
done
for service in "$UNIT" "${UNITS[@]}"; do systemctl is-active "$service"; done
BEFORE=$(identity)
HTTP_BASE=$(http_status)
case "$HTTP_BASE" in 303|401) ;; *) exit 1;; esac
verify_http base
BACKUP=$(mktemp -d /var/backups/rakurs-web.XXXXXXXX)
tar -cpf "$BACKUP/files.tar" -C / "${PATHS[@]}"
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
echo BASELINE=PASS
replace(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.deploy.XXXXXXXX")
    install -o "$(stat -c %u "$dst")" -g "$(stat -c %g "$dst")" -m "$(stat -c %a "$dst")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
relink(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.alias.XXXXXXXX")
    rm "$tmp"; ln "$src" "$tmp"; mv -fT "$tmp" "$dst"
}
ARMED=1
systemctl stop "$UNIT"
for dst in "${PATHS[@]}"; do
    first=${GROUP_FIRST[${INODE[$dst]}]}
    if [[ "$dst" == "$first" ]]; then replace "$WORK/new/${SOURCE[$dst]}" "/$dst"
    else relink "/$first" "/$dst"; fi
done
verify_installed new
echo ALIASES_PRESERVED=PASS
systemctl start "$UNIT"
ready
verify_http new
test "$BEFORE" = "$(identity)"
for service in "$UNIT" "${UNITS[@]}"; do systemctl is-active "$service"; done
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
ARMED=0
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
echo POLLER_DECODER_NGINX_UNCHANGED=PASS
echo MYSQL_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo V166_WEB_MAIN_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
; then
    for service in rakurs-pv-hourly.timer rakurs-pv-refresh.service; do
        state=$(systemctl show "$service" -p ActiveState --value)
        [[ "$state" == inactive ]] || { echo "STOP_PV_WORKER_STATE=$service:$state"; exit 1; }
    done
    echo PV_WORKERS_INACTIVE=PASS
fi
WORK=$(mktemp -d)
BACKUP=
ARMED=0
PATHS=() ASSETS=()
declare -A SOURCE INODE LINK_COUNT GROUP_FIRST
identity(){ systemctl show "${UNITS[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
https(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -sS "$@"; }
http_status(){ https -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){
    for i in {1..15}; do
        if systemctl is-active --quiet "$UNIT" && [[ "$(http_status || true)" == "$HTTP_BASE" ]]; then return 0; fi
        sleep 1
    done
    return 1
}
verify_http(){
    local version=$1 f
    for f in "${ASSETS[@]}"; do
        https -f "https://$DOMAIN/static/$f" -o "$WORK/http.tmp" || return 1
        cmp "$WORK/http.tmp" "$WORK/$version/static/$f" || return 1
        echo "HTTPS_MATCH=$f"
    done
}
verify_installed(){
    local version=$1 dst key actual
    local -A seen=() groups=()
    for dst in "${PATHS[@]}"; do
        cmp "$WORK/$version/${SOURCE[$dst]}" "/$dst" || return 1
        [[ ! -L "/$dst" ]] || return 1
        key=${INODE[$dst]}
        actual=$(stat -c '%d:%i' "/$dst") || return 1
        if [[ -v groups[$key] ]]; then [[ "${groups[$key]}" == "$actual" ]] || return 1; else groups[$key]=$actual; fi
        if [[ -v seen[$actual] ]]; then [[ "${seen[$actual]}" == "$key" ]] || return 1; else seen[$actual]=$key; fi
        [[ "$(stat -c %h "/$dst")" == "${LINK_COUNT[$key]}" ]] || return 1
    done
}
restore(){
    systemctl stop "$UNIT" &&
        rm -f -- "${PATHS[@]/#//}" &&
        tar -xpf "$BACKUP/files.tar" -C / &&
        verify_installed base &&
        systemctl start "$UNIT" && ready && verify_http base
}
finish(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        rc=1
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM

for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")"
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
    dst="${WEB#/}/$f"; PATHS+=("$dst"); SOURCE[$dst]=$f
    case "$f" in
        static/*)
            name=${f#static/}
            dst="${PUBLIC#/}/$name"; PATHS+=("$dst"); SOURCE[$dst]=$f
            ASSETS+=("$name")
            if [[ "$f" == *.js ]]; then node --check "$WORK/new/$f"; fi ;;
        *.py)
            /var/lib/rakurs/.venv/bin/python -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/new/$f" ;;
    esac
done
for dst in "${PATHS[@]}"; do
    [[ -f "/$dst" && ! -L "/$dst" && "$(realpath "/$dst")" == "/$dst" ]]
    cmp "$WORK/base/${SOURCE[$dst]}" "/$dst"
    key=$(stat -c '%d:%i' "/$dst")
    INODE[$dst]=$key
    LINK_COUNT[$key]=$(( ${LINK_COUNT[$key]:-0} + 1 ))
    if [[ -v GROUP_FIRST[$key] ]]; then
        cmp "$WORK/new/${SOURCE[$dst]}" "$WORK/new/${SOURCE[${GROUP_FIRST[$key]}]}"
    else GROUP_FIRST[$key]=$dst; fi
done
# Reject any link to a file outside the exact manifest, rather than break it.
verify_installed base
for f in "${ASSETS[@]}"; do
    if [[ "$f" == app.js || "$f" == app-stable-20261124.js ]]; then cmp "$WORK/new/static/$f" "$WORK/new/static/app-parallel-twin-20261125.js"; fi
done
for service in "$UNIT" "${UNITS[@]}"; do systemctl is-active "$service"; done
BEFORE=$(identity)
HTTP_BASE=$(http_status)
case "$HTTP_BASE" in 303|401) ;; *) exit 1;; esac
verify_http base
BACKUP=$(mktemp -d /var/backups/rakurs-web.XXXXXXXX)
tar -cpf "$BACKUP/files.tar" -C / "${PATHS[@]}"
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
echo BASELINE=PASS
replace(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.deploy.XXXXXXXX")
    install -o "$(stat -c %u "$dst")" -g "$(stat -c %g "$dst")" -m "$(stat -c %a "$dst")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
relink(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.alias.XXXXXXXX")
    rm "$tmp"; ln "$src" "$tmp"; mv -fT "$tmp" "$dst"
}
ARMED=1
systemctl stop "$UNIT"
for dst in "${PATHS[@]}"; do
    first=${GROUP_FIRST[${INODE[$dst]}]}
    if [[ "$dst" == "$first" ]]; then replace "$WORK/new/${SOURCE[$dst]}" "/$dst"
    else relink "/$first" "/$dst"; fi
done
verify_installed new
echo ALIASES_PRESERVED=PASS
systemctl start "$UNIT"
ready
verify_http new
test "$BEFORE" = "$(identity)"
for service in "$UNIT" "${UNITS[@]}"; do systemctl is-active "$service"; done
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
ARMED=0
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
echo POLLER_DECODER_NGINX_UNCHANGED=PASS
echo MYSQL_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo V166_WEB_MAIN_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
