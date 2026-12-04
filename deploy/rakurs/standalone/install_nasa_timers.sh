#!/usr/bin/env bash
# Opt-in ongoing NASA location sharing. Never run from normal UI deployment.
set -Eeuo pipefail
umask 077
MODE="${1:---check}"
APPROVE="${2:-}"
[[ "$MODE" == --check || "$MODE" == --apply ]]
[[ "$#" -le 2 ]]
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
UNITS=(rakurs-nasa-refresh@.service rakurs-nasa-daily.timer rakurs-nasa-weekly.timer)
for unit in "${UNITS[@]}"; do test -s "$HERE/$unit"; done
grep -Fxq 'Unit=rakurs-nasa-refresh@35.service' "$HERE/rakurs-nasa-daily.timer"
grep -Fxq 'Unit=rakurs-nasa-refresh@180.service' "$HERE/rakurs-nasa-weekly.timer"
grep -Fq -- '--approve-location-sharing --rolling-days %i' "$HERE/rakurs-nasa-refresh@.service"
echo NASA_TIMER_PREFLIGHT=PASS
[[ "$MODE" == --apply ]] || exit 0
[[ "$APPROVE" == --approve-location-sharing ]] || { echo 'STOP: explicit approval of recurring NASA requests required' >&2; exit 2; }
sudo -v
# Root worker must not execute code or dependencies writable by the web user.
sudo /usr/bin/python3 -I -B - <<'PY'
from pathlib import Path
import stat
for name in ("/opt", "/opt/rakurs", "/opt/rakurs/standalone",
             "/opt/rakurs/standalone/weather_history.py",
             "/opt/rakurs/standalone/solar_forecast.py",
             "/opt/rakurs/standalone/__init__.py"):
    p=Path(name)
    if name.endswith("__init__.py") and not p.exists() and not p.is_symlink():
        continue
    st=p.lstat()
    assert st.st_uid==0 and not st.st_mode & 0o022 and not stat.S_ISLNK(st.st_mode), name
    assert stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode), name
print("NASA_ROOT_CODE_PERMISSIONS=PASS")
PY
sudo cmp "$HERE/weather_history.py" /opt/rakurs/standalone/weather_history.py
sudo cmp "$HERE/solar_forecast.py" /opt/rakurs/standalone/solar_forecast.py
sudo /usr/bin/python3 -I -B - <<'PY'
import sys
sys.path.insert(0,"/opt/rakurs")
from standalone.solar_forecast import load_config
assert load_config(), "NASA site config not enabled"
print("NASA_SITE_CONFIG=PASS")
PY
for unit in "${UNITS[@]}"; do
  target="/etc/systemd/system/$unit"
  if sudo test -e "$target" || sudo test -L "$target"; then
    sudo test -f "$target" && sudo test ! -L "$target"
    sudo cmp "$HERE/$unit" "$target" || { echo "STOP: customized $unit" >&2; exit 2; }
  fi
done
for unit in "${UNITS[@]}"; do
  target="/etc/systemd/system/$unit"
  if ! sudo test -e "$target"; then
    sudo install -o root -g root -m 0644 "$HERE/$unit" "$target"
  fi
done
sudo systemctl daemon-reload
sudo systemd-analyze verify /etc/systemd/system/rakurs-nasa-refresh@.service /etc/systemd/system/rakurs-nasa-daily.timer /etc/systemd/system/rakurs-nasa-weekly.timer
sudo systemctl enable --now rakurs-nasa-daily.timer rakurs-nasa-weekly.timer
systemctl is-active --quiet rakurs-nasa-daily.timer
systemctl is-active --quiet rakurs-nasa-weekly.timer
systemctl list-timers --all rakurs-nasa-daily.timer rakurs-nasa-weekly.timer --no-pager
echo NASA_TIMERS=PASS
echo MYSQL_WRITES=0 MODBUS_COMMANDS=0
