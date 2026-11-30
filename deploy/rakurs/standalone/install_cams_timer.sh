#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
MODE="${1:---check}"
APPROVE="${2:-}"
[[ "$MODE" == --check || "$MODE" == --apply ]]
[[ "$#" -le 2 ]]
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
UNITS=(rakurs-cams-refresh.service rakurs-cams-daily.timer)
for unit in "${UNITS[@]}"; do test -s "$HERE/$unit"; done
grep -Fxq 'Unit=rakurs-cams-refresh.service' "$HERE/rakurs-cams-daily.timer"
grep -Fq -- '--apply --approve-location-sharing' "$HERE/rakurs-cams-refresh.service"
echo CAMS_TIMER_PREFLIGHT=PASS
[[ "$MODE" == --apply ]] || exit 0
[[ "$APPROVE" == --approve-location-sharing ]] || { echo 'STOP: explicit recurring ADS location sharing approval required' >&2; exit 2; }
sudo -v
# Root-only execution paths: never import user-writable Python code.
sudo /usr/bin/python3 -I -B - <<'PY'
from pathlib import Path
import os,stat
for name in ("/opt","/opt/rakurs","/opt/rakurs/standalone","/opt/rakurs/standalone/cams_refresh.py","/opt/rakurs/standalone/solar_resource.py","/opt/rakurs/standalone/weather_history.py","/opt/rakurs/standalone/solar_forecast.py","/opt/rakurs/standalone/__init__.py"):
    p=Path(name)
    if name.endswith("__init__.py") and not p.exists() and not p.is_symlink():continue
    st=p.lstat()
    assert st.st_uid==0 and not st.st_mode & 0o022 and not stat.S_ISLNK(st.st_mode),name
venv=Path("/opt/rakurs-cams-ads")
for p in [venv,*venv.rglob("*")]:
    st=p.lstat()
    assert st.st_uid==0,p
    if p.is_symlink():
        target=p.resolve(strict=True)
        assert target.is_relative_to(venv) or target.is_relative_to("/usr/bin"),p
        continue
    assert not st.st_mode & 0o022,p
print("CAMS_ROOT_CODE_PERMISSIONS=PASS")
PY
for module in cams_refresh.py solar_resource.py weather_history.py solar_forecast.py; do
  sudo cmp "$HERE/$module" "/opt/rakurs/standalone/$module"
done
sudo /opt/rakurs-cams-ads/bin/python -I -B -c "import sys; sys.path.insert(0,'/opt/rakurs'); from standalone.cams_refresh import main; main()" --check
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
sudo systemd-analyze verify /etc/systemd/system/rakurs-cams-refresh.service /etc/systemd/system/rakurs-cams-daily.timer
# Run the actual service once before enabling the timer.
sudo systemctl start rakurs-cams-refresh.service
sudo systemctl enable --now rakurs-cams-daily.timer
systemctl is-active --quiet rakurs-cams-daily.timer
systemctl list-timers --all rakurs-cams-daily.timer --no-pager
echo CAMS_TIMER=PASS
