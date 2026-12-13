#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
SHA=${1:?main commit}
RELEASE=${2:?release gate run}
INFRA=${3:?infrastructure run}
PYTHON="$HOME/.venvs/rakurs-browser/bin/python"
test -x "$PYTHON"
CSV="${4:-$HOME/RAKURS-V166-WIRE-20261213-152852-IuMUJ7SE/frames.partial.csv}"
test -s "$CSV"
test "$(sha256sum "$CSV" | cut -d" " -f1)" = "371a206d078381bbc8ad4da6279cf1c433875e0796d66de79ef53caac1b890ef"
test "$(git rev-parse origin/main)" = "$SHA"
git show "$SHA:deploy/rakurs/standalone/ops/deploy_v166_web_main.sh" |
    bash -s -- "$SHA" "$RELEASE" "$INFRA"
test "$(git rev-parse HEAD)" = "$SHA"
for service in rakurs-standalone rakurs-poller rakurs-decoder nginx; do
    systemctl is-active "$service.service"
done
LOG=$(mktemp "$HOME/RAKURS-V166-GRID_FRAMES-$(date +%Y%m%d-%H%M%S)-XXXXXXXX.log")
echo "REPORT=$LOG"
systemctl is-active rakurs-alert-monitor.timer
PREVIEW=0
sudo -u rakurs env RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
    RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
    RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
    timeout 20s /var/lib/rakurs/.venv/bin/python -I -B - <<'CHECK' 2>&1 | tee "$LOG" || PREVIEW=$?
import json,sys
sys.path.insert(0,"/opt/rakurs")
from standalone import app as web, alert_monitor as monitor
from standalone.paired_snapshot import physical_pair

with web.app.app_context():
    devices = physical_pair(web.parallel_registered_devices())
    if not devices:
        raise SystemExit("Physical pair unavailable")
    rules = monitor.load_rules()
    sample = {}
    for slot in (1,2):
        for phase in (1,2,3):
            name = "grid_l%d_voltage"%phase
            sample[slot,phase] = dict(slot=slot,signal=name)
    values = monitor.rule_readings(web.current_selected_signal_rows,devices,{1,2},sample)
    verified = 0
    for r in sample.values():
        item = values.get((r["slot"],r["signal"]))
        if not item or item["unit"] not in ("V","В"):
            continue
        probe = dict(r,unit=item["unit"],threshold="30",hysteresis="0",direction="below",gap=180)
        result,_ = monitor.condition_for(probe,item,monitor.utc_now())
        if result is not None:
            verified += 1
        if monitor.condition_for(probe,dict(item,register_verified=False),monitor.utc_now())[0] is not None:
            raise SystemExit("Unverified reading reached threshold")
    print("GRID_RULE_PREVIEW",json.dumps(dict(verified=verified,expected=6,configured=len(rules),persisted=False)))
    if verified != 6:
        raise SystemExit("Grid threshold evidence requires review")
CHECK
"$PYTHON" -B tests/manual_rakurs_v166_grid_frames.py "$CSV" </dev/tty 2>&1 | tee -a "$LOG"
test "$PREVIEW" = 0
git log -1 --format='%H %s'
echo "RAKURS_V166_GRID_FRAMES=PASS G7=OPEN"
