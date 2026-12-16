#!/usr/bin/env bash
# Read-only deployment inventory. No secret contents, DDL, writes or restarts.
set -Eeuo pipefail
umask 077
REV=${1:?expected candidate SHA}
[[ "$REV" =~ ^[a-f0-9]{40}$ && "$REV" == "$(git rev-parse FETCH_HEAD)" ]]
BASE=f6fa20f8461c6d0b6c5d117b17cb1a6dce04fed1
P=deploy/rakurs/standalone
git merge-base --is-ancestor "$BASE" "$REV"
sudo -v
echo "CANDIDATE=$REV READ_ONLY=YES"
echo "=== LIVE UNITS ==="
for u in rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service rakurs-site-rollup.service rakurs-rollup.service rakurs-mppt-rollup.service rakurs-history-cache.service; do
    echo "UNIT=$u"
    systemctl show "$u" -p LoadState -p ActiveState -p Result -p User -p Group -p WorkingDirectory --no-pager
done
echo "=== LIVE WEB BASELINE ==="
FAIL=0
for f in app.py file_import.py jsonl_intake.py templates/index.html static/rakurs-system-routes.js static/app.js static/app-stable-20261124.js static/app-parallel-twin-20261125.js; do
    if git show "$BASE:$P/$f" | sudo cmp -s - "/opt/rakurs/standalone/$f"; then
        echo "WEB_BASELINE=$f PASS"
    else
        echo "WEB_BASELINE=$f MISMATCH"
        FAIL=$((FAIL+1))
    fi
    if [[ "$f" == static/* ]]; then
        if git show "$BASE:$P/$f" | sudo cmp -s - "/var/www/rakurs-static/${f#static/}"; then
            echo "PUBLIC_BASELINE=$f PASS"
        else
            echo "PUBLIC_BASELINE=$f MISMATCH"
            FAIL=$((FAIL+1))
        fi
        sudo stat -c 'LINK=%d:%i:%h %n' "/opt/rakurs/standalone/$f" "/var/www/rakurs-static/${f#static/}"
    fi
done
echo "=== NEW SERVICE PATHS ==="
for f in /opt/rakurs-import-worker /opt/rakurs-import-dispatch /etc/rakurs-import-worker /etc/rakurs-import-dispatch /etc/rakurs/import_api_password /opt/rakurs/standalone/import_job_api.py /etc/systemd/system/rakurs-import-worker.service /etc/systemd/system/rakurs-import-worker.timer /etc/systemd/system/rakurs-import-dispatch.service /etc/systemd/system/rakurs-import-dispatch.socket; do
    if sudo test -e "$f" || sudo test -L "$f"; then
        sudo stat -c 'EXISTS=%F %U:%G %a %n' "$f"
        FAIL=$((FAIL+1))
    else
        echo "ABSENT=$f"
    fi
done
if getent passwd rakurs-import-worker >/dev/null; then
    echo "NEW_OS_ACCOUNT_EXISTS=YES"
    FAIL=$((FAIL+1))
else
    echo "NEW_OS_ACCOUNT_EXISTS=NO"
fi
echo "=== DEPENDENCY PATHS (METADATA ONLY) ==="
for f in /opt/rakurs-rollup/packages /opt/rakurs-site-rollup /opt/rakurs-mppt-rollup /var/lib/rakurs/.venv/bin/python /opt/rakurs-decoder/.venv/bin/python /etc/rakurs/mysql-ca.pem /etc/rakurs-decoder/mysql-ca.pem /etc/rakurs/import_password /etc/rakurs/mysql_password /etc/rakurs-decoder/mysql_password /var/lib/rakurs-jsonl-inbox /var/cache/rakurs-history /run/lock/rakurs-release; do
    if sudo test -e "$f"; then
        sudo stat -c 'PATH=%F %U:%G %a %n' "$f"
    else
        echo "MISSING=$f"
        FAIL=$((FAIL+1))
    fi
done
echo "=== REQUIRED EXECUTABLES ==="
for f in /usr/bin/python3 /usr/bin/setpriv /usr/bin/systemd-run /usr/bin/systemctl /usr/bin/flock; do
    if [[ -x "$f" ]]; then echo "EXEC=$f PASS"; else echo "EXEC=$f MISSING"; FAIL=$((FAIL+1)); fi
done
echo "PREFLIGHT_ISSUES=$FAIL"
echo "MYSQL_WRITES=0 DEPLOYED=NO SERVICES_RESTARTED=0"
test "$FAIL" -eq 0
echo IMPORT_DEPLOY_PREFLIGHT=PASS
