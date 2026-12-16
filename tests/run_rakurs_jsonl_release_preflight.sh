#!/usr/bin/env bash
# JSONL intake release baseline only. No deployment, database connection or Modbus.
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8
export SYSTEMD_PAGER=cat
[[ $# == 3 && $EUID == 0 ]]
REPO=$1
OPERATOR=$2
TARGET=$3
PREFIX=deploy/rakurs/standalone
WEB=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
UNIT=rakurs-standalone.service
[[ "$TARGET" =~ ^[0-9a-f]{40}$ ]]
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
gituser cat-file -e "$TARGET^{commit}"
BASE=$(gituser rev-parse origin/main)
LOCAL=$(gituser rev-parse HEAD)
echo "TARGET=$TARGET"
echo "ORIGIN_MAIN=$BASE"
echo "LOCAL_HEAD=$LOCAL"
echo "LOCAL_BRANCH=$(gituser branch --show-current)"
echo "CHECKOUT_DIRTY=$(if [[ -z "$(gituser status --porcelain)" ]]; then echo NO; else echo YES; fi)"
gituser merge-base --is-ancestor "$BASE" "$TARGET"
echo TARGET_DESCENDS_FROM_MAIN=YES
check_file(){
    local source=$1 installed=$2 actual base_blob local_blob target_blob state
    base_blob=$(gituser rev-parse "$BASE:$PREFIX/$source" 2>/dev/null || true)
    local_blob=$(gituser rev-parse "$LOCAL:$PREFIX/$source" 2>/dev/null || true)
    target_blob=$(gituser rev-parse "$TARGET:$PREFIX/$source" 2>/dev/null || true)
    if [[ -L "$installed" ]]; then
        echo "FILE path=$installed state=SYMLINK_REVIEW"
        return
    fi
    if [[ ! -e "$installed" ]]; then
        echo "FILE path=$installed state=ABSENT main_blob=$base_blob target_blob=$target_blob"
        return
    fi
    if [[ ! -f "$installed" || "$(realpath "$installed")" != "$installed" ]]; then
        echo "FILE path=$installed state=UNSAFE_PATH"
        return
    fi
    actual=$(gituser hash-object --stdin < "$installed")
    state=UNMATCHED
    if [[ "$actual" == "$base_blob" ]]; then state=MAIN; fi
    if [[ "$actual" == "$local_blob" && "$state" == UNMATCHED ]]; then state=LOCAL_HEAD; fi
    if [[ "$actual" == "$target_blob" ]]; then state=TARGET; fi
    echo "FILE path=$installed state=$state blob=$actual main_blob=$base_blob local_blob=$local_blob target_blob=$target_blob stat=$(stat -c '%U:%G:%a:%h:%d:%i' "$installed")"
}
for file in app.py jsonl_intake.py templates/index.html; do
    check_file "$file" "$WEB/$file"
done
for asset in app.js app-stable-20261124.js app-parallel-twin-20261125.js \
    rakurs-system-routes.js rakurs-mobile-nav-20261126.js; do
    check_file "static/$asset" "$WEB/static/$asset"
    check_file "static/$asset" "$PUBLIC/$asset"
done
echo "=== SYSTEMD BASELINE (non-secret properties only) ==="
systemctl show "$UNIT" -p FragmentPath -p DropInPaths -p User -p Group \
    -p ActiveState -p SubState -p MainPID -p ProtectSystem -p StateDirectory
for service in rakurs-poller.service rakurs-decoder.service nginx.service \
    rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer; do
    systemctl show "$service" -p Id -p ActiveState -p MainPID
done
fragment=$(systemctl show "$UNIT" -p FragmentPath --value)
if [[ -n "$fragment" && -f "$fragment" && ! -L "$fragment" ]]; then
    check_file rakurs-standalone.service "$fragment"
fi
echo "=== NGINX BASELINE ==="
# Do not emit the complete effective configuration (may contain private settings).
if nginx -t >/dev/null 2>&1; then echo NGINX_CONFIG=PASS; else echo NGINX_CONFIG=FAIL; fi
nginx -T 2>/dev/null | awk '
    /^# configuration file / {source=$0; sub(/^# configuration file /,"",source); sub(/:$/,"",source)}
    /^[[:space:]]*server_name[[:space:]]/ && /rakurs[.]zakryttya[.]org[.]ua/ {
        if (!seen[source]++) print "RAKURS_VHOST_SOURCE=" source
    }
    /^[[:space:]]*location[[:space:]]+=[[:space:]]+\/api\/v1\/jsonl-intake[[:space:]]*[{]/ {found++}
    END {print "JSONL_LOCATION_COUNT=" (found+0)}
'
echo "=== INBOX BASELINE ==="
if [[ -L /var/lib/rakurs-jsonl-inbox ]]; then
    echo INBOX=SYMLINK_REVIEW
elif [[ -e /var/lib/rakurs-jsonl-inbox ]]; then
    echo "INBOX_STAT=$(stat -c '%F:%U:%G:%a' /var/lib/rakurs-jsonl-inbox)"
    echo INBOX_PRESENT=YES
else
    echo INBOX_PRESENT=NO
fi
echo "=== HTTPS BASELINE (no credentials) ==="
for route in /api/v1/status /api/v1/jsonl-intake /api/v1/jsonl-intake/schema; do
    if code=$(curl --noproxy '*' --resolve rakurs.zakryttya.org.ua:443:127.0.0.1 \
        --max-time 8 -sS -o /dev/null -w '%{http_code}' "https://rakurs.zakryttya.org.ua$route"); then
        echo "HTTP path=$route status=$code"
    else
        echo "HTTP path=$route status=UNAVAILABLE"
    fi
done
echo MYSQL_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo SERVICE_RESTARTS=0
echo LIVE_FILES_CHANGED=0
echo JSONL_PREFLIGHT=COMPLETE_REPORT_ONLY
