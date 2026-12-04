#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
BASE=7e1e9303d4de4d13e889b357023af639873dc0c5
TARGET=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
REPORT="$HOME/RAKURS-V86-10-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
ASSETS=(rakurs-v7-model.js rakurs-v7.js rakurs-equipment-routes.js app-parallel-twin-20261125.js app.js app-stable-20261124.js)
FILES=(templates/index.html)
for file in "${ASSETS[@]}"; do FILES+=("static/$file"); done
CHANGED=0
BACKUP=""
cleanup(){
    local status=$?
    set +e
    if [ "$status" -ne 0 ] && [ "$CHANGED" -eq 1 ]; then
        echo "=== FILE ROLLBACK ==="
        for file in "${FILES[@]}"; do sudo cp -a "$BACKUP/backend/$file" "$TARGET/$file.rollback" && sudo mv -Tf "$TARGET/$file.rollback" "$TARGET/$file" || echo "ROLLBACK_FAILED=$file"; done
        for file in "${ASSETS[@]}"; do sudo cp -a "$BACKUP/public/$file" "$PUBLIC/$file.rollback" && sudo mv -Tf "$PUBLIC/$file.rollback" "$PUBLIC/$file" || echo "ROLLBACK_FAILED=$file"; done
        sudo systemctl restart rakurs-standalone.service
        systemctl is-active rakurs-standalone.service
    fi
    echo "EXIT_STATUS=$status"
    echo "REPORT=$REPORT"
}
trap cleanup EXIT
sudo -v
git -C "$ROOT" merge-base --is-ancestor "$BASE" HEAD
echo "=== ACTIVE INTEGRITY ==="
for file in "${FILES[@]}"; do git -C "$ROOT" show "$BASE:deploy/rakurs/standalone/$file" | sudo cmp - "$TARGET/$file"; done
for file in "${ASSETS[@]}"; do sudo cmp "$TARGET/static/$file" "$PUBLIC/$file"; done
echo "BASE_INTEGRITY=PASS"
echo "=== TARGETED TESTS ==="
for file in "${ASSETS[@]}"; do node --check "$HERE/static/$file"; done
node "$ROOT/tests/test_rakurs_v7_model.js"
python3 - "$HERE" <<'PY'
import hashlib,re,sys
from pathlib import Path
p=Path(sys.argv[1])
html=(p/"templates/index.html").read_text()
for f in ("rakurs-v7-model.js","rakurs-v7.js","app-parallel-twin-20261125.js"):
    b=(p/"static"/f).read_bytes()
    sha=hashlib.sha1(b"blob "+str(len(b)).encode()+bytes([0])+b).hexdigest()[:16]
    assert f+"?v=git-"+sha in html,(f,sha)
b=(p/"static/rakurs-equipment-routes.js").read_bytes()
sha=hashlib.sha1(b"blob "+str(len(b)).encode()+bytes([0])+b).hexdigest()[:16]
for f in ("app.js","app-stable-20261124.js","app-parallel-twin-20261125.js"):
    assert 'key==="equipment"?"git-'+sha+'"' in (p/"static"/f).read_text(),f
print("ASSET_CACHE_KEYS=PASS")
PY
# Browser test runs locally if dependencies are already installed.
# No downloads, no production login, no synthetic measurements inserted.
BROWSER_PY=""
for candidate in python3 /var/lib/rakurs/.venv/bin/python; do
    if "$candidate" -c 'from pathlib import Path; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); ok=Path(p.chromium.executable_path).is_file(); p.stop(); raise SystemExit(0 if ok else 1)' >/dev/null 2>&1; then
        BROWSER_PY="$candidate"; break
    fi
done
if [ -n "$BROWSER_PY" ]; then "$BROWSER_PY" "$ROOT/tests/test_rakurs_v86_10_live_refresh.py"; else echo "BROWSER_TEST=NOT_RUN_LOCAL_CHROMIUM_UNAVAILABLE"; fi
echo "=== BACKUP ==="
BACKUP="$(sudo mktemp -d /var/backups/rakurs-v86-10.XXXXXXXX)"
for file in "${FILES[@]}"; do
    sudo install -d "$BACKUP/backend/$(dirname "$file")"
    sudo cp -a "$TARGET/$file" "$BACKUP/backend/$file"
done
sudo install -d "$BACKUP/public"
for file in "${ASSETS[@]}"; do sudo cp -a "$PUBLIC/$file" "$BACKUP/public/$file"; done
echo "BACKUP=$BACKUP"
CHANGED=1
for file in "${FILES[@]}"; do
    sudo install -o root -g rakurs -m 0640 "$HERE/$file" "$TARGET/$file.new"
    sudo mv -Tf "$TARGET/$file.new" "$TARGET/$file"
    sudo cmp "$HERE/$file" "$TARGET/$file"
done
for file in "${ASSETS[@]}"; do
    sudo install -o root -g root -m 0644 "$HERE/static/$file" "$PUBLIC/$file.new"
    sudo mv -Tf "$PUBLIC/$file.new" "$PUBLIC/$file"
    sudo cmp "$HERE/static/$file" "$PUBLIC/$file"
done
sudo systemctl restart rakurs-standalone.service
for service in rakurs-poller rakurs-decoder rakurs-standalone nginx; do echo "SERVICE=$service"; systemctl is-active "$service.service"; done
echo "MYSQL_WRITES=0 MODBUS_COMMANDS=0"
echo "RAKURS_V86_10_DEPLOY=PASS"
