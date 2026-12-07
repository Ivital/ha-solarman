#!/usr/bin/env bash
# Reconcile only audited older web copies; never change poller/decoder or publish legacy assets.
set -Eeuo pipefail
umask 077
REF=$1
MODE=$2
[[ "$MODE" == --apply || "$MODE" == --check ]]
SRC="$REF/deploy/rakurs/standalone"
WEB=/opt/rakurs/standalone
PY=/var/lib/rakurs/.venv/bin/python
UNIT=rakurs-standalone.service
UNITFILE=/etc/systemd/system/$UNIT
DOMAIN=rakurs.zakryttya.org.ua
WORK=$(mktemp -d /tmp/rakurs-reconcile.XXXXXXXX)
TEST=$(runuser -u rakurs -- mktemp -d /tmp/rakurs-reconcile-test.XXXXXXXX)
ARMED=0
BACKUP=
OLD=(
"candidate_capture.py:130795ad118a9a3b1871d1bbd10141e983e72975"
"decoder_worker.py:a417dd24c7e4e32960a7f59ea8e425e62b7deded"
"full_register_scan.py:78ba4e2457986f897eaaed8cf101bc09897cfab8"
"poll_worker.py:8a2370daf66dd0409bd3751058ac9b0ceebadefd"
"verified_decode.py:f9076f8881dca733697d3e248affd13ef18af024"
"static/app-parallel-20261124.js:346cfeeafa7ecc5b71017823dae812fad63a65ba"
"static/app-parallel-archive-20261124.js:2e79aea059d13a67ce0e37e8773d193fece1f07c"
"static/parallel-archive-20261124.css:6e7c516994a50fa8023034c051b7542cc74290cf"
"static/parallel-ui-20261124.css:0ff6afedf8b42030e7b8468109772f802d7ae082"
)
ADD=(paired_capture.py persistent_rtu.py capture_outbox.py)
CHANGED=()
NEW=()
UNIT_CHANGE=0
ready(){
    local code
    for i in {1..12}; do
        code=$(curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status" || true)
        if [[ "$code" == 401 ]] && systemctl is-active --quiet "$UNIT"; then return 0; fi
        sleep 1
    done
    return 1
}
restore(){
    systemctl stop "$UNIT" || return 1
    local f
    for f in "${CHANGED[@]}"; do cp -a "$BACKUP/web/$f" "$WEB/$f" || return 1; done
    for f in "${NEW[@]}"; do rm -f "$WEB/$f" || return 1; done
    if ((UNIT_CHANGE)); then cp -a "$BACKUP/unit" "$UNITFILE" || return 1; fi
    systemctl daemon-reload || return 1
    systemctl start "$UNIT" || return 1
    ready
}
cleanup(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if ((ARMED)); then
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        ((rc!=0)) || rc=1
    fi
    rm -rf -- "$WORK" "$TEST"
    exit "$rc"
}
trap cleanup EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM
for service in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service; do systemctl is-active "$service"; done
POLL=$(systemctl show rakurs-poller.service -p MainPID --value)
DEC=$(systemctl show rakurs-decoder.service -p MainPID --value)
NGINX=$(systemctl show nginx.service -p MainPID --value)
ready
echo '=== EXACT AUDIT BASELINE ==='
test -f "$SRC/history_cache.py"
cmp "$SRC/history_cache.py" "$WEB/history_cache.py"
cmp "$SRC/app.py" "$WEB/app.py"
for item in "${OLD[@]}"; do
    f=${item%:*}; hash=${item#*:}
    test -f "$WEB/$f" && test ! -L "$WEB/$f"
    test -f "$SRC/$f"
    if cmp -s "$WEB/$f" "$SRC/$f"; then echo "ALREADY_MATCH=$f"; continue; fi
    test "$(git -C /tmp hash-object --no-filters "$WEB/$f")" = "$hash"
    CHANGED+=("$f")
    echo "VERIFIED_OLD=$f"
done
for f in "${ADD[@]}"; do
    test -f "$SRC/$f"
    if [[ -e "$WEB/$f" || -L "$WEB/$f" ]]; then
        cmp "$WEB/$f" "$SRC/$f"
    else NEW+=("$f")
    fi
done
if ! cmp -s "$UNITFILE" "$SRC/$UNIT"; then
    test ! -L "$UNITFILE"
    test "$(git -C /tmp hash-object --no-filters "$UNITFILE")" = 30b498c2bed915ea44d9868a1f9404291c92104f
    UNIT_CHANGE=1
fi
# Compare the source bytes for every other installed web module and static file.
# Do not touch unknown files, nor mirror archived assets into the public directory.
while IFS= read -r -d '' f; do
    rel=${f#"$WEB/"}
    [[ "$rel" == */__pycache__/* || "$rel" == *.pyc ]] && continue
    [[ -f "$SRC/$rel" ]] || { echo "UNTRACKED_WEB=$rel"; exit 1; }
    found=0
    for old in "${CHANGED[@]}"; do [[ "$old" != "$rel" ]] || found=1; done
    ((found)) || cmp "$f" "$SRC/$rel"
done < <(find "$WEB" \( -type f -o -type l \) -print0)
echo '=== STAGED IMPORT AND SYNTAX CHECK ==='
mkdir "$TEST/standalone"
chown rakurs:rakurs "$TEST/standalone"
# Copy only the repository Python files required by the installed web package.
for f in "$WEB/"*.py; do install -o rakurs -g rakurs -m 0600 "$SRC/${f##*/}" "$TEST/standalone/${f##*/}"; done
for f in "${ADD[@]}"; do install -o rakurs -g rakurs -m 0600 "$SRC/$f" "$TEST/standalone/$f"; done
(
    cd "$TEST"
    runuser -u rakurs -- env PYTHONPATH="$TEST" PYTHONDONTWRITEBYTECODE=1 "$PY" -B -P - <<'PY'
from pathlib import Path
import ast
for p in Path("standalone").glob("*.py"):
    ast.parse(p.read_bytes(), filename=str(p))
from standalone.full_register_scan import catalog_addresses
from standalone.register_decoder import plan_candidate_reads
import standalone.poll_worker, standalone.paired_capture, standalone.verified_decode
print("WEB_MODBUS_IMPORTS=PASS")
PY
)
# Validate canonical unit syntax without starting it.
cp "$SRC/$UNIT" "$WORK/$UNIT"
systemd-analyze verify "$WORK/$UNIT"
# Additional root: actual rollup implementation is a separate release tree.
echo '=== ROLLUP SOURCE AUDIT ==='
/usr/bin/python3 -I -B - "$REF" <<'PY'
import hashlib, os, sys
from pathlib import Path
root=Path("/opt/rakurs-rollup")
ref=Path(sys.argv[1])
source=root/"deploy/rakurs"
counts={"match":0,"different":0,"unknown":0}
if not source.is_dir():
    print("ROLLUP_SOURCE_ROOT_MISSING")
else:
    for p in sorted(source.rglob("*")):
        if not p.is_file() or p.suffix==".pyc" or "__pycache__" in p.parts: continue
        q=ref/"deploy/rakurs"/p.relative_to(source)
        name=str(p.relative_to(root))
        if not p.resolve().is_relative_to(root.resolve()) or not q.is_file():
            counts["unknown"]+=1
            print("ROLLUP_UNKNOWN",name)
            continue
        a,b=p.read_bytes(),q.read_bytes()
        if a==b: counts["match"]+=1
        else:
            counts["different"]+=1
            print("ROLLUP_DIFFERENT",name,"actual_sha256="+hashlib.sha256(a).hexdigest(),"expected_sha256="+hashlib.sha256(b).hexdigest())
print("ROLLUP_COUNTS",counts)
PY
echo '=== SITE CONFIGURATION IDENTITIES (NO CONTENT) ==='
for unit in "$UNIT" rakurs-poller.service rakurs-alert-monitor.service rakurs-rollup.service; do
    systemctl show "$unit" -p User -p ProtectSystem -p NoNewPrivileges -p CacheDirectory -p StateDirectory -p MemoryMax -p TasksMax
    for f in $(systemctl show "$unit" -p DropInPaths --value); do
        echo "DROPIN_SHA256 $unit $(basename "$f") $(sha256sum "$f" | cut -d' ' -f1)"
    done
done
# A private marker is expected, and must not be publicly readable.
test "$(stat -c %a /var/www/rakurs-static/.rakurs-static-managed)" = 600
code=$(curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN/static/.rakurs-static-managed")
echo "PRIVATE_STATIC_MARKER_HTTP=$code"
[[ "$code" == 403 || "$code" == 404 ]]
echo 'RECONCILIATION_PREFLIGHT=PASS'
[[ "$MODE" == --apply ]] || exit 0
if ((${#CHANGED[@]}==0 && ${#NEW[@]}==0 && UNIT_CHANGE==0)); then
    echo RECONCILIATION_ALREADY_MATCHES=YES
    exit 0
fi
BACKUP=$(mktemp -d /var/backups/rakurs-v103-3-reconcile.XXXXXXXX)
mkdir "$BACKUP/web"
for f in "${CHANGED[@]}"; do
    mkdir -p "$BACKUP/web/$(dirname "$f")"
    cp -a "$WEB/$f" "$BACKUP/web/$f"
done
if ((UNIT_CHANGE)); then cp -a "$UNITFILE" "$BACKUP/unit"; fi
replace(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.reconcile.XXXXXXXX")
    install -o "$(stat -c %u "$dst")" -g "$(stat -c %g "$dst")" -m "$(stat -c %a "$dst")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
echo "BACKUP=$BACKUP"
ARMED=1
systemctl stop "$UNIT"
for f in "${CHANGED[@]}"; do replace "$SRC/$f" "$WEB/$f"; done
for f in "${NEW[@]}"; do
    install -o "$(stat -c %u "$WEB/app.py")" -g "$(stat -c %g "$WEB/app.py")" -m "$(stat -c %a "$WEB/app.py")" "$SRC/$f" "$WEB/$f"
done
if ((UNIT_CHANGE)); then
    replace "$SRC/$UNIT" "$UNITFILE"
    systemctl daemon-reload
fi
for item in "${OLD[@]}"; do f=${item%:*}; cmp "$WEB/$f" "$SRC/$f"; done
for f in "${ADD[@]}"; do cmp "$WEB/$f" "$SRC/$f"; done
cmp "$UNITFILE" "$SRC/$UNIT"
systemctl start "$UNIT"
ready
# Confirm that the installed web user can import the catalog and its dependencies.
(
    cd /tmp
    runuser -u rakurs -- env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 "$PY" -B -P - <<'PY'
from standalone.full_register_scan import catalog_addresses
from standalone.register_decoder import plan_candidate_reads
import standalone.paired_capture
print("INSTALLED_WEB_MODBUS_IMPORTS=PASS")
PY
)
for service in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service; do systemctl is-active "$service"; done
test "$(systemctl show rakurs-poller.service -p MainPID --value)" = "$POLL"
test "$(systemctl show rakurs-decoder.service -p MainPID --value)" = "$DEC"
test "$(systemctl show nginx.service -p MainPID --value)" = "$NGINX"
systemctl is-active rakurs-history-cache.timer
echo '=== FINAL WEB TREE VERIFICATION ==='
while IFS= read -r -d '' f; do
    rel=${f#"$WEB/"}
    [[ "$rel" == */__pycache__/* || "$rel" == *.pyc ]] && continue
    cmp "$f" "$SRC/$rel"
done < <(find "$WEB" \( -type f -o -type l \) -print0)
echo WEB_TREE_EXACT=PASS
ARMED=0
echo "WEB_REPLACED=${#CHANGED[@]}"
echo "WEB_ADDED=${#NEW[@]}"
echo "SYSTEMD_BASE_SYNCED=$UNIT_CHANGE"
echo POLLER_RESTARTED=NO DECODER_RESTARTED=NO NGINX_RESTARTED=NO MYSQL_WRITES=0
echo "RECOVERY_DIRECTORY=$BACKUP"
echo RAKURS_V103_3_RECONCILE=PASS
