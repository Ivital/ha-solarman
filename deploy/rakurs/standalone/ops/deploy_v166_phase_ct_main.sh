#!/usr/bin/env bash
# Install only a pinned, accepted main release. No database or collector changes.
set -Eeuo pipefail
umask 077
BASE=842c80a6db5652ed8be021247cdb451e9fbb1892
EXPECTED=${1:?Provide green main SHA}
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]]
cd /home/ivital/deye-monitoring-src
REPO=$PWD
PREFIX=deploy/rakurs/standalone
REPORT="$HOME/RAKURS-V166-PHASE-CT-DEPLOY-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$BASE" "$EXPECTED"
# Reject unrelated runtime changes in this narrowly scoped release.
EXPECTED_DIFF=$(printf '%s\n' "$PREFIX"/{ops/deploy_v166_phase_ct_main.sh,templates/index.html,static/rakurs-equipment-routes.js,static/rakurs-parallel-routes.js,static/rakurs-v7.js,static/rakurs-v7-model.js,static/rakurs-product-charts.js,static/app-parallel-twin-20261125.js,static/app.js,static/app-stable-20261124.js} | LC_ALL=C sort)
test "$(git diff --name-only "$BASE" "$EXPECTED" -- "$PREFIX" | LC_ALL=C sort)" = "$EXPECTED_DIFF"
case "$(git rev-parse HEAD)" in "$BASE"|"$EXPECTED") ;; *) echo UNEXPECTED_LOCAL_HEAD; exit 1;; esac
# Require the approved helper itself from the same main commit.
git show "$EXPECTED:$PREFIX/ops/deploy_v166_phase_ct_main.sh" >/dev/null
sudo -v
git merge --ff-only "$EXPECTED"
test "$(git rev-parse HEAD)" = "$EXPECTED"
sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- "$REPO" "$(id -un)" "$BASE" "$EXPECTED" <<'ROOT'
set -Eeuo pipefail
umask 077
REPO=$1 OPERATOR=$2 BASE=$3 EXPECTED=$4
WEB=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
PREFIX=deploy/rakurs/standalone
UNIT=rakurs-standalone.service
DOMAIN=rakurs.zakryttya.org.ua
WORK=$(mktemp -d /tmp/rakurs-resource-deploy.XXXXXXXX)
BACKUP=
ARMED=0
OLD=(templates/index.html)
NEW=()
PRIMARY=(rakurs-equipment-routes.js rakurs-parallel-routes.js rakurs-v7.js rakurs-v7-model.js rakurs-product-charts.js app-parallel-twin-20261125.js)
ALIASES=(app.js app-stable-20261124.js)
ASSETS=("${PRIMARY[@]}" "${ALIASES[@]}")
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
identity(){ systemctl show rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
http_status(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){
    local code
    for i in {1..12}; do
        code=$(http_status || true)
        if [[ "$code" == "$HTTP_BASE" ]] && systemctl is-active --quiet "$UNIT"; then return 0; fi
        sleep 1
    done
    return 1
}
verify_http(){
    local root=$1 f
    for f in "${ASSETS[@]}"; do
        curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -fsS "https://$DOMAIN/static/$f" -o "$WORK/http.tmp" || return 1
        cmp "$WORK/http.tmp" "$root/static/$f" || return 1
        echo "HTTPS_MATCH=$f"
    done
}
restore(){
    systemctl stop "$UNIT" || return 1
    local f
    for f in "${OLD[@]}" "${NEW[@]}"; do rm -f "$WEB/$f" || return 1; done
    for f in "${ASSETS[@]}"; do rm -f "$WEB/static/$f" "$PUBLIC/$f" || return 1; done
    tar -xpf "$BACKUP/files.tar" -C / || return 1
    systemctl start "$UNIT" || return 1
    ready && verify_http "$WORK/base" || return 1
}
finish(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        ((rc!=0)) || rc=1
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test "$(gituser branch --show-current)" = main
mkdir -p "$WORK/base" "$WORK/new"
FILES=("${OLD[@]}")
for f in "${ASSETS[@]}"; do FILES+=("static/$f"); done
for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")"
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
    cmp "$WORK/base/$f" "$WEB/$f"
done
for f in "${NEW[@]}"; do
    test ! -e "$WEB/$f" && test ! -L "$WEB/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
done
for f in "${ASSETS[@]}"; do cmp "$WORK/base/static/$f" "$PUBLIC/$f"; done
# Preserve the actual baseline alias layout rather than assume symlinks.
declare -A ALIAS_KIND
for dir in "$WEB/static" "$PUBLIC"; do
    for f in "${PRIMARY[@]}"; do
        test -f "$dir/$f" && test ! -L "$dir/$f" || exit 1
    done
    for f in "${ALIASES[@]}"; do
        dst="$dir/$f"
        primary="$dir/app-parallel-twin-20261125.js"
        test -f "$dst"
        if [[ -L "$dst" ]]; then
            test "$(readlink -f "$dst")" = "$(readlink -f "$primary")"
            kind=symlink
        elif [[ "$dst" -ef "$primary" ]]; then
            kind=hardlink
        else
            kind=regular
        fi
        ALIAS_KIND["$dst"]=$kind
        echo "BASELINE_ALIAS=$dst:$kind"
        cmp "$WORK/new/static/$f" "$WORK/new/static/app-parallel-twin-20261125.js"
    done
done
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer; do systemctl is-active "$s"; done
BEFORE=$(identity)
HTTP_BASE=$(http_status)
case "$HTTP_BASE" in 303|401) ;; *) echo "UNEXPECTED_HTTP=$HTTP_BASE"; exit 1;; esac
verify_http "$WORK/base"
echo BASELINE=PASS
BACKUP=$(mktemp -d /var/backups/rakurs-resource.XXXXXXXX)
B=()
for f in "${FILES[@]}"; do B+=("${WEB#/}/$f"); done
for f in "${ASSETS[@]}"; do B+=("${PUBLIC#/}/$f"); done
tar -cpf "$BACKUP/files.tar" -C / "${B[@]}"
tar -tf "$BACKUP/files.tar" >/dev/null
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
replace(){
    local src=$1 dst=$2 reference=$3 tmp
    tmp=$(mktemp "$(dirname "$dst")/.resource.XXXXXXXX")
    install -o "$(stat -c %u "$reference")" -g "$(stat -c %g "$reference")" -m "$(stat -c %a "$reference")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
# Validate staged Python and static payloads.
: # Python runtime unchanged
for f in "${PRIMARY[@]}"; do node --check "$WORK/new/static/$f"; done
python3 - "$WORK/new" <<'PY'
import hashlib,re,sys
from pathlib import Path
root=Path(sys.argv[1])
def blob(path):
    b=path.read_bytes()
    return "git-"+hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()[:16]
html=(root/"templates/index.html").read_text()
for f in ("app-parallel-twin-20261125.js","rakurs-v7.js","rakurs-v7-model.js","rakurs-product-charts.js"):
    assert f'/static/{f}?v={blob(root/"static"/f)}' in html
app=(root/"static/app-parallel-twin-20261125.js").read_text()
for route in ("equipment","parallel"):
    assert 'key==="'+route+'"?"'+blob(root/"static"/("rakurs-"+route+"-routes.js"))+'"' in app
print("STAGED_ASSET_VERSIONS=PASS")
PY
ARMED=1
systemctl stop "$UNIT"
for f in "${OLD[@]}"; do replace "$WORK/new/$f" "$WEB/$f" "$WEB/$f"; done
for f in "${NEW[@]}"; do replace "$WORK/new/$f" "$WEB/$f" "$WEB/app.py"; done
for f in "${PRIMARY[@]}"; do
    replace "$WORK/new/static/$f" "$WEB/static/$f" "$WEB/static/$f"
    replace "$WORK/new/static/$f" "$PUBLIC/$f" "$PUBLIC/$f"
done
for dir in "$WEB/static" "$PUBLIC"; do
    for f in "${ALIASES[@]}"; do
        dst="$dir/$f"
        case "${ALIAS_KIND[$dst]}" in
            symlink) ;; # Keep the existing link and its target string.
            hardlink)
                tmp=$(mktemp "$dir/.alias.XXXXXXXX")
                rm "$tmp"
                ln "$dir/app-parallel-twin-20261125.js" "$tmp"
                mv -fT "$tmp" "$dst"
                ;;
            regular)
                replace "$WORK/new/static/$f" "$dst" "$dst"
                ;;
            *) exit 1 ;;
        esac
    done
done
for f in "${FILES[@]}" "${NEW[@]}"; do cmp "$WORK/new/$f" "$WEB/$f"; done
for f in "${ASSETS[@]}"; do cmp "$WORK/new/static/$f" "$PUBLIC/$f"; done
for dir in "$WEB/static" "$PUBLIC"; do
    for f in "${ALIASES[@]}"; do
        dst="$dir/$f"
        primary="$dir/app-parallel-twin-20261125.js"
        case "${ALIAS_KIND[$dst]}" in
            symlink) test -L "$dst"; test "$(readlink -f "$dst")" = "$(readlink -f "$primary")" ;;
            hardlink) test ! -L "$dst"; test "$dst" -ef "$primary" ;;
            regular) test ! -L "$dst"; test ! "$dst" -ef "$primary" ;;
            *) exit 1 ;;
        esac
        echo "ALIAS_PRESERVED=$dst:${ALIAS_KIND[$dst]}"
    done
done
systemctl start "$UNIT"
ready
verify_http "$WORK/new"
test "$BEFORE" = "$(identity)"
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer; do systemctl is-active "$s"; done
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
ARMED=0
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
echo POLLER_DECODER_NGINX_UNCHANGED=PASS
echo MYSQL_SCHEMA_CHANGES=0
echo MODBUS_COMMANDS_SENT=0
echo MYSQL_WRITES=0
echo V166_PHASE_CT_MAIN_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
ROOT
