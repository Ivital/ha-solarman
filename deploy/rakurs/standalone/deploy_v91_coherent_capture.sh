#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
BASE=ca27f683d1996ceca96c6f3e8da7c5c2e177edf5
POLLER=/opt/rakurs-poller/standalone
FILE=full_register_scan.py
REPORT="$HOME/RAKURS-V91-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
BACKUP=""
CHANGED=0
cleanup(){
    local status=$?
    set +e
    if [ "$status" -ne 0 ] && [ "$CHANGED" -eq 1 ]; then
        echo "=== POLLER ROLLBACK ==="
        sudo cp -a "$BACKUP/$FILE" "$POLLER/$FILE.rollback" &&
        sudo mv -Tf "$POLLER/$FILE.rollback" "$POLLER/$FILE" &&
        sudo cmp "$BACKUP/$FILE" "$POLLER/$FILE" &&
        sudo systemctl restart rakurs-poller.service &&
        systemctl is-active rakurs-poller.service &&
        echo "ROLLBACK=PASS" || echo "ROLLBACK=FAIL"
    fi
    echo "EXIT_STATUS=$status"
    echo "REPORT=$REPORT"
}
trap cleanup EXIT
sudo -v
git -C "$ROOT" merge-base --is-ancestor "$BASE" HEAD
echo "=== ACTIVE V90.3 INTEGRITY ==="
git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/$FILE" | sudo cmp - "$POLLER/$FILE"
for f in poll_worker.py candidate_capture.py; do sudo cmp "$HERE/$f" "$POLLER/$f"; done
for f in decoder_worker.py verified_decode.py; do sudo cmp "$HERE/$f" "/opt/rakurs-decoder/standalone/$f"; done
for f in app.py templates/index.html static/rakurs-v7.js static/rakurs-v7-model.js; do sudo cmp "$HERE/$f" "/opt/rakurs/standalone/$f"; done
for f in rakurs-v7.js rakurs-v7-model.js; do sudo cmp "$HERE/static/$f" "/var/www/rakurs-static/$f"; done
echo "BASE_INTEGRITY=PASS"
echo "=== REGRESSION ==="
for t in test_rakurs_full_register_scan.py test_rakurs_v90_balance.py test_rakurs_v91_capture.py; do
    sudo env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONDONTWRITEBYTECODE=1 /opt/rakurs-decoder/.venv/bin/python "$ROOT/tests/$t" -v
done
accept(){
    sudo -u rakurs-decoder env PYTHONPATH="$ROOT/deploy/rakurs" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs-decoder/mysql-ca.pem RAKURS_DECODER_PASSWORD_FILE=/etc/rakurs-decoder/mysql_password /opt/rakurs-decoder/.venv/bin/python -m standalone.accept_v91_capture "$@"
}
SINCE="$(accept --mark)"
echo "SERVER_UTC_MARK=$SINCE"
BACKUP="$(sudo mktemp -d /var/backups/rakurs-v91.XXXXXXXX)"
sudo cp -a "$POLLER/$FILE" "$BACKUP/$FILE"
echo "BACKUP=$BACKUP"
CHANGED=1
sudo cp -a "$POLLER/$FILE" "$POLLER/$FILE.new"
sudo sh -c 'cat "$1" > "$2"' sh "$HERE/$FILE" "$POLLER/$FILE.new"
sudo mv -Tf "$POLLER/$FILE.new" "$POLLER/$FILE"
sudo cmp "$HERE/$FILE" "$POLLER/$FILE"
sudo systemctl restart rakurs-poller.service
systemctl is-active rakurs-poller.service
echo "=== NEW PHYSICAL CAPTURES ==="
accept --since "$SINCE" --timeout 300
for service in rakurs-poller rakurs-decoder rakurs-standalone nginx; do echo "SERVICE=$service"; systemctl is-active "$service.service"; done
echo "MODBUS_WRITE_COMMANDS=0 CHECKPOINT_RESET=0"
echo "RAKURS_V91_DEPLOY=PASS"
