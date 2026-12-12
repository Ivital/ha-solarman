#!/usr/bin/env bash
# Separate opt-in. Normal UI deploy only validates source units.
set -Eeuo pipefail
umask 077
MODE="${1:---check}"
[[ "$MODE" == --check || "$MODE" == --apply ]]
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
UNITS=(rakurs-pv-refresh.service rakurs-pv-hourly.timer)
for unit in "${UNITS[@]}"; do test -s "$HERE/$unit"; done
grep -Fxq 'User=rakurs' "$HERE/rakurs-pv-refresh.service"
grep -Fxq 'ProtectSystem=strict' "$HERE/rakurs-pv-refresh.service"
grep -Fxq 'ReadWritePaths=/var/cache/rakurs-weather' "$HERE/rakurs-pv-refresh.service"
grep -Fxq 'Unit=rakurs-pv-refresh.service' "$HERE/rakurs-pv-hourly.timer"
grep -Fxq 'OnCalendar=hourly' "$HERE/rakurs-pv-hourly.timer"
echo PV_TIMER_PREFLIGHT=PASS
if [[ "$MODE" == --check ]]; then
  [[ "$#" -le 1 ]]
  exit 0
fi
[[ "$#" == 2 && "$2" == --approve-recurring-provider-requests ]] || { echo 'STOP: explicit recurring provider approval required' >&2; exit 2; }
sudo -v
for module in pv_forecast.py pv_topology_forecast.py pv_profile.py solar_forecast.py; do
  sudo cmp "$HERE/$module" "/opt/rakurs/standalone/$module"
done
# Local readiness only. Never enable a disabled or unconfirmed profile.
sudo -u rakurs /usr/bin/python3 -I -B -c "import sys; sys.path.insert(0, '/opt/rakurs'); from standalone.pv_forecast import main; main()" --check-refresh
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
sudo systemd-analyze verify /etc/systemd/system/rakurs-pv-refresh.service /etc/systemd/system/rakurs-pv-hourly.timer
sudo systemctl enable --now rakurs-pv-hourly.timer
sudo systemctl start --no-block rakurs-pv-refresh.service
systemctl is-active --quiet rakurs-pv-hourly.timer
systemctl list-timers --all rakurs-pv-hourly.timer --no-pager
echo PV_TIMER=PASS
echo PV_FIRST_REFRESH=REQUESTED_NOT_YET_VERIFIED
