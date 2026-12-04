#!/usr/bin/env bash
# V66: strict web/alert TLS and independently exercised poller sandbox.
# No SQL DDL/DML, Modbus requests, poller starts, or commissioning.
set -Eeuo pipefail
umask 077
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(git -C "$here" rev-parse --show-toplevel)"
head="$(git -C "$root" rev-parse HEAD)"
mode="${1:---check}"
[[ "$mode" == --check || "$mode" == --apply ]]
web=rakurs-standalone.service
alert=rakurs-alert-monitor.service
timer=rakurs-alert-monitor.timer
poll=rakurs-poller.service
conf=/etc/systemd/system
ca=/etc/rakurs/mysql-ca.pem
source_ca=/etc/rakurs-poller/mysql-ca.pem
tls="$here/v66-web-tls.conf"
hard="$here/v66-poller-hardening.conf"
for f in "$tls" "$hard" "$here/v66_unit_layout.py"; do test -s "$f"; done
echo "V66_RELEASE=$head"
if [[ "$mode" == --check ]]; then
    [[ $# -le 1 ]]
    echo "V66_OFFLINE_PREFLIGHT=PASS"
    exit 0
fi
[[ $# == 3 && "$2" == --git-ref && "$3" == "$head" && "$head" =~ ^[0-9a-f]{40}$ ]]
[[ -z "$(git -C "$root" status --porcelain --untracked-files=no)" ]]
[[ "$(id -u)" != 0 ]]
sudo -v
exec 9>"$HOME/.rakurs-v66-deploy.lock"
flock -n 9
safe_poller() {
    [[ "$(systemctl show "$poll" -p ActiveState --value)" == inactive ]] &&
    [[ "$(systemctl show "$poll" -p UnitFileState --value)" == disabled ]] &&
    sudo test ! -e /etc/rakurs-poller/commissioned &&
    sudo test ! -L /etc/rakurs-poller/commissioned
}
safe_poller
systemctl is-active --quiet "$web"
systemctl is-active --quiet "$timer"
for u in "$web" "$alert" "$poll"; do
    [[ "$(systemctl show "$u" -p FragmentPath --value)" == "$conf/$u" ]]
    sudo test -f "$conf/$u"
    sudo test ! -L "$conf/$u"
    if [[ "$u" == "$web" ]]; then
        sudo cat "$conf/$u" | python3 "$here/v66_unit_layout.py" "$here/$u"
    else
        sudo cmp "$here/$u" "$conf/$u"
    fi
done
[[ "$(systemctl show "$web" -p DropInPaths --value)" == "$conf/$web.d/59-weather-cache.conf" ]]
weather="$conf/$web.d/59-weather-cache.conf"
sudo test -f "$weather"
sudo test ! -L "$weather"
sudo cat "$weather" | python3 "$here/v66_unit_layout.py" --weather
[[ "$(systemctl show "$web" -p CacheDirectory --value)" == rakurs-weather ]]
[[ "$(systemctl show "$web" -p CacheDirectoryMode --value)" == 0750 ]]
echo 'V66_UNIT_LAYOUT=PASS'
for u in "$alert" "$poll"; do
    [[ -z "$(systemctl show "$u" -p DropInPaths --value)" ]]
done
for u in "$web" "$alert" "$poll"; do
    dest="$conf/$u.d/66-security.conf"
    sudo test ! -e "$dest"
    sudo test ! -L "$dest"
    sudo test ! -L "$conf/$u.d"
done
sudo test ! -e "$ca"
sudo test ! -L "$ca"
sudo test -f "$source_ca"
sudo test ! -L "$source_ca"
[[ "$(sudo stat -c '%a:%U:%G' "$source_ca")" == 640:root:rakurs-poller ]]
fp="$(sudo openssl x509 -in "$source_ca" -outform DER | sha256sum | cut -d' ' -f1)"
[[ "$fp" == bb52052db45389412bc3b600b6ee25572f43af86c904cfc95eb1fb5c51b27ab3 ]]
sudo -u rakurs test ! -r /etc/rakurs-poller/mysql_password
sudo -u rakurs-poller test ! -r /etc/rakurs/mysql_password
# Baseline: loopback web port is actually reachable before testing denial.
curl --noproxy '*' --max-time 5 -fsS -o /dev/null http://127.0.0.1:8765/
probe='import errno, hashlib, socket
from pathlib import Path
from standalone.provision_mysql_ingest import connect, validate_connection
status = dict(line.split(":",1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
assert int(status["CapBnd"].strip(),16)==0
assert status["Seccomp"].strip()=="2"
assert status["NoNewPrivs"].strip()=="1"
db=connect("rakurs_ingest",Path("/etc/rakurs-poller/mysql_password").read_text().strip())
try:
    validate_connection(db)
    assert hashlib.sha256(db._sock.getpeercert(binary_form=True)).hexdigest()=="c2d9d523937abb5ac0fdadadf6f8f5da9a239a9bc122ffcd2c25c92c9900228a"
finally:
    db.close()
print("SANDBOX_SQL_TLS=PASS",flush=True)
try:
    with socket.create_connection(("127.0.0.1",8765),timeout=3):
        raise RuntimeError("Forbidden loopback connection succeeded")
except TimeoutError:
    pass
except OSError as exc:
    if exc.errno not in (errno.EPERM,errno.EACCES):
        raise
print("SANDBOX_NETWORK_DENIAL=PASS",flush=True)
'
props=()
while IFS= read -r line; do
    [[ "$line" == *=* && "$line" != \#* ]] || continue
    props+=("--property=$line")
done < "$hard"
echo '=== TRANSIENT POLLER SANDBOX PROBE (NO WORKER) ==='
sudo systemd-run --wait --pipe --collect --quiet \
    --unit="rakurs-v66-probe-$(openssl rand -hex 6)" \
    --property=User=rakurs-poller --property=Group=rakurs-poller \
    --property=WorkingDirectory=/opt/rakurs-poller \
    --property=NoNewPrivileges=yes --property=ProtectSystem=strict \
    --property=ProtectHome=yes --property=PrivateTmp=yes \
    --property=PrivateDevices=yes \
    --property='InaccessiblePaths=/etc/rakurs /var/lib/rakurs /opt/rakurs' \
    --property='RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6' \
    --property=RuntimeMaxSec=45 \
    "${props[@]}" \
    --setenv=PYTHONPATH=/opt/rakurs-poller \
    --setenv=PYTHONNOUSERSITE=1 --setenv=PYTHONDONTWRITEBYTECODE=1 \
    --setenv=RAKURS_MYSQL_REQUIRE_TLS=1 \
    --setenv=RAKURS_MYSQL_CA_FILE="$source_ca" \
    /opt/rakurs-poller/.venv/bin/python -c "$probe" </dev/null
safe_poller
created=()
ca_created=0
timer_stopped=0
web_changed=0
complete=0
cleanup() {
    rc=$?
    trap - EXIT
    if [[ "$complete" != 1 ]]; then
        set +e
        bad=0
        for dest in "${created[@]}"; do sudo rm -f -- "$dest" || bad=1; done
        if [[ "$ca_created" == 1 ]]; then sudo rm -f -- "$ca" || bad=1; fi
        sudo systemctl daemon-reload || bad=1
        if [[ "$web_changed" == 1 ]]; then sudo systemctl restart "$web" || bad=1; fi
        if [[ "$timer_stopped" == 1 ]]; then sudo systemctl start "$timer" || bad=1; fi
        systemctl is-active --quiet "$web" || bad=1
        systemctl is-active --quiet "$timer" || bad=1
        safe_poller || bad=1
        echo "V66_ROLLBACK_STATUS=$bad"
        [[ "$rc" != 0 ]] || rc=1
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo '=== INSTALL TRUST ANCHOR AND DROP-INS ==='
timer_stopped=1
sudo systemctl stop "$timer"
# Allow an in-flight oneshot to finish normally before changing its environment.
for attempt in $(seq 1 60); do
    [[ "$(systemctl show "$alert" -p ActiveState --value)" == inactive ]] && break
    sleep 1
done
[[ "$(systemctl show "$alert" -p ActiveState --value)" == inactive ]]
ca_created=1
sudo install -o root -g rakurs -m 0640 "$source_ca" "$ca"
sudo -u rakurs test -r "$ca"
sudo -u rakurs test ! -w "$ca"
sudo -u rakurs-poller test ! -r "$ca"
for u in "$web" "$alert" "$poll"; do
    sudo install -d -o root -g root -m 0755 "$conf/$u.d"
    dest="$conf/$u.d/66-security.conf"
    file="$tls"
    [[ "$u" != "$poll" ]] || file="$hard"
    created+=("$dest")
    sudo install -o root -g root -m 0644 "$file" "$dest"
done
sudo systemd-analyze verify "$conf/$web" "$conf/$alert" "$conf/$poll"
sudo systemctl daemon-reload
safe_poller
echo '=== WEB STRICT TLS READ-ONLY ACCEPTANCE ==='
sudo -u rakurs env PYTHONPATH=/opt/rakurs PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
    RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
    RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
    RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE="$ca" \
    /var/lib/rakurs/.venv/bin/python -c '
import hashlib
from standalone.app import open_db
db=open_db()
try:
    assert hashlib.sha256(db._sock.getpeercert(binary_form=True)).hexdigest()=="c2d9d523937abb5ac0fdadadf6f8f5da9a239a9bc122ffcd2c25c92c9900228a"
    with db.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM rakurs_devices")
        assert cur.fetchone()["n"]==2
finally:
    db.close()
print("WEB_SQL_TLS=PASS")
'
web_changed=1
sudo systemctl restart "$web"
for attempt in $(seq 1 30); do
    if curl --noproxy '*' --max-time 3 -fsS -o /dev/null http://127.0.0.1:8765/; then break; fi
    sleep 1
done
systemctl is-active --quiet "$web"
curl --noproxy '*' --max-time 10 -fsS -o /dev/null https://rakurs.zakryttya.org.ua/
pid="$(systemctl show "$web" -p MainPID --value)"
sudo python3 - "$pid" <<'PY'
from pathlib import Path
import sys
env=dict(v.split(b"=",1) for v in Path(f"/proc/{int(sys.argv[1])}/environ").read_bytes().split(b"\0") if b"=" in v)
assert env[b"RAKURS_MYSQL_REQUIRE_TLS"]==b"1"
assert env[b"RAKURS_MYSQL_CA_FILE"]==b"/etc/rakurs/mysql-ca.pem"
print("WEB_RUNNING_TLS_POLICY=PASS")
PY
echo '=== ALERT MONITOR ACCEPTANCE ==='
start="$(date +%s)"
sudo systemctl start "$alert"
[[ "$(systemctl show "$alert" -p Result --value)" == success ]]
sudo python3 - "$start" <<'PY'
import json,sys
from datetime import datetime
from pathlib import Path
state=json.loads(Path("/var/lib/rakurs-alerts/state.json").read_text())
checked=datetime.fromisoformat(state["checked_at_utc"].replace("Z","+00:00")).timestamp()
assert checked>=int(sys.argv[1])
assert state["rules"]["mysql"]["phase"]=="normal"
print("ALERT_MYSQL_HEALTH=PASS")
PY
sudo systemctl start "$timer"
systemctl is-active --quiet "$timer"
safe_poller
sudo systemd-analyze security --no-pager "$poll"
echo 'MYSQL_WRITES=0 MODBUS_COMMANDS=0 POLLER_STARTED=NO'
complete=1
echo 'RAKURS_V66_SECURITY=PASS'
