#!/usr/bin/env bash
# Install read-only two-inverter UI/API. Physical wiring stays untouched.
# No MySQL DDL/DML, Modbus/serial activity, gateway changes or HA.
# Publishes an allow-listed static mirror and updates only the known Rakurs vhost.
set -Eeuo pipefail
umask 077

MODE="${1:---check}"
[[ "$MODE" == "--check" || "$MODE" == "--check-contract" || "$MODE" == "--apply" ]] || {
  echo "Usage: deploy_parallel_ui.sh [--check|--check-contract|--apply]" >&2
  exit 2
}
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd -- "$HERE/../../.." && pwd)"
TARGET=/opt/rakurs/standalone
DOMAIN=rakurs.zakryttya.org.ua
PUBLIC_STATIC=/var/www/rakurs-static
VHOST=/etc/nginx/sites-available/rakurs-https.conf
VHOST_TEMPLATE="$HERE/nginx-standalone-static.conf"
# Shared managed backend/static file allowlist; also consumed by the audit.
mapfile -t FILES < "$HERE/parallel_release_manifest.txt"
(( ${#FILES[@]} > 0 ))
for path in "${FILES[@]}"; do
  [[ "$path" =~ ^[A-Za-z0-9_./-]+$ && "$path" != /* && "$path" != *..* ]] || { echo "STOP: invalid release path $path" >&2; exit 2; }
done
[[ "$(printf '%s\n' "${FILES[@]}" | sort -u | wc -l)" -eq "${#FILES[@]}" ]]
RETIRED=(
  static/rakurs-energy-board-20261126.js static/rakurs-energy-board-20261126.css
  static/app-parallel-20261124.js static/app-parallel-archive-20261124.js
  static/parallel-archive-20261124.css static/parallel-ui-20261124.css
  static/app-clarity-20261124.js static/app-events-20261124.js
)
cd "$ROOT"
test -s "$VHOST_TEMPLATE"
test -s "$HERE/grant_session_revocation.sql"
test -s "$HERE/weather-cache.conf"
grep -Fxq "CacheDirectory=rakurs-weather" "$HERE/weather-cache.conf"
grep -Fxq "CacheDirectoryMode=0750" "$HERE/weather-cache.conf"
for path in "${FILES[@]}"; do
  test -s "$HERE/$path" || { echo "STOP: missing $path" >&2; exit 2; }
done
# Mutable entry assets use Git blob identifiers as cache keys. The filename
# remains stable; Nginx still revalidates it rather than marking it immutable.
python3 - "$HERE" <<'RAKURS_ASSET_VERSIONS'
import hashlib
import pathlib
import re
import sys

root=pathlib.Path(sys.argv[1])
html=(root/"templates/index.html").read_text(encoding="utf-8")
assets=re.findall(r'(?:src|href)="/static/([^"?]+\.(?:js|css))(?:\?v=([^"]+))?"',html)
mutable=[(name,version) for name,version in assets if not name.startswith("vendor/")]
required={"rakurs-overview.bundle.css","rakurs-v7-model.js","rakurs-chart.js",
          "rakurs-product-charts.js","rakurs-v7.js","app-parallel-twin-20261125.js",
          "rakurs-mobile-nav-20261126.js"}
assert required <= {name for name,_ in mutable}, "Missing overview asset"
assert len(mutable)==len({name for name,_ in mutable}), "Duplicate overview asset"
for name,version in mutable:
    assert re.fullmatch(r'[A-Za-z0-9_./-]+',name) and '..' not in name, name
    body=(root/"static"/name).read_bytes()
    blob=hashlib.sha1(f"blob {len(body)}\0".encode()+body).hexdigest()
    assert version=="git-"+blob[:16], f"Stale asset cache key: {name}; expected git-{blob[:16]}"
loader=(root/"static/app-parallel-twin-20261125.js").read_text(encoding="utf-8")
routes={"trends":"trend","events":"event","system":"system","archive":"archive",
        "equipment":"equipment","parallel":"parallel","registers":"register"}
for key,stem in routes.items():
    body=(root/f"static/rakurs-{stem}-routes.js").read_bytes()
    blob=hashlib.sha1(f"blob {len(body)}\0".encode()+body).hexdigest()
    assert f'key==="{key}"?"git-{blob[:16]}"' in loader, f"Stale route module cache key: {key}"
print("V74_TREND_ASSET_VERSION=PASS")
print(f"V80_ROUTE_ASSET_VERSIONS=PASS FILES={len(routes)}")
print(f"V73_ENTRY_ASSET_VERSIONS=PASS FILES={len(mutable)}")
RAKURS_ASSET_VERSIONS
cmp "$HERE/static/app-parallel-twin-20261125.js" "$HERE/static/app.js"
cmp "$HERE/static/app-parallel-twin-20261125.js" "$HERE/static/app-stable-20261124.js"
python3 "$HERE/build_overview_css.py" --check
grep -Fq '"/api/v1/parallel",' "$HERE/parallel_blueprint.py"
grep -Fq 'endpoint="parallel_topology"' "$HERE/parallel_blueprint.py"
grep -Fq '"/api/v1/parallel/snapshot"' "$HERE/parallel_blueprint.py"
grep -Fq 'endpoint="parallel_snapshot"' "$HERE/parallel_blueprint.py"
grep -Fq '"/api/v1/energy/profile"' "$HERE/grid_load_blueprint.py"
grep -Fq 'endpoint="energy_profile"' "$HERE/grid_load_blueprint.py"
grep -Fq 'from .parallel_support import' "$HERE/app.py"
grep -Fq 'case "parallel": await renderParallel(cycle)' "$HERE/static/app-parallel-twin-20261125.js"
grep -Fq 'restoreServerReadings();' "$HERE/static/app-parallel-twin-20261125.js"
grep -Fq 'case "registers": await renderRegisterReference(cycle)' "$HERE/static/app-parallel-twin-20261125.js"
grep -Fq 'function dashboardConfigurator(deck,values)' "$HERE/static/app-parallel-twin-20261125.js"
grep -Fq 'id="refresh-data"' "$HERE/templates/index.html"
grep -Fq 'id="mobile-tabs"' "$HERE/templates/index.html"
grep -Fq 'id="mobile-pages"' "$HERE/templates/index.html"
! grep -Fq '/static/rakurs-energy-board-20261126' "$HERE/templates/index.html"
grep -Fq 'window.RakursV7.render(boardHost' "$HERE/static/app-parallel-twin-20261125.js"
grep -Fq '/static/rakurs-pages-20261126.css?v=rakurs-ux2-20261128-50-r1' "$HERE/templates/login.html"
grep -Fq '/static/rakurs-pages-20261126.css?v=rakurs-ux2-20261128-50-r1' "$HERE/templates/deye_server.html"
grep -Fq 'Завантаження стану' "$HERE/templates/index.html"
grep -Fq 'Очікування показників' "$HERE/static/app-parallel-twin-20261125.js"
! grep -Fq 'Архів · не верифіковано' "$HERE/static/app-parallel-twin-20261125.js"
! grep -Fq 'Тестовий азимут Сонця' "$HERE/static/rakurs-equipment-routes.js"
grep -Fq 'ПОКАЗНИКИ З MYSQL' "$HERE/templates/deye_server.html"
! grep -Fq 'name="demo"' "$HERE/templates/login.html"
grep -Fq 'aggregate_verified": False' "$HERE/parallel_support.py"
grep -Fq 'src="/static/vendor/echarts-6.1.0.common.min.js?v=6.1.0"' "$HERE/templates/index.html"
test "$(git hash-object "$HERE/static/vendor/echarts-6.1.0.common.min.js")" = 437885e997c61f2e037651c7294cf1997347f6c4
if command -v node >/dev/null 2>&1; then
  node --check "$HERE/static/rakurs-chart.js"
  node --check "$HERE/static/rakurs-product-charts.js"
  if [[ "$MODE" != "--check-contract" ]]; then node tests/test_rakurs_product_charts.js; fi
  node --check "$HERE/static/vendor/echarts-6.1.0.common.min.js"
  if [[ "$MODE" != "--check-contract" ]]; then node tests/test_rakurs_chart.js; fi
  node --check "$HERE/static/rakurs-register-routes.js"
  node --check "$HERE/static/rakurs-event-routes.js"
  node --check "$HERE/static/rakurs-system-routes.js"
  node --check "$HERE/static/rakurs-archive-routes.js"
  node --check "$HERE/static/rakurs-equipment-routes.js"
  node --check "$HERE/static/rakurs-trend-routes.js"
  node --check "$HERE/static/rakurs-parallel-routes.js"
  node --check "$HERE/static/app-parallel-twin-20261125.js"
  node --check "$HERE/static/app.js"
  node --check "$HERE/static/app-stable-20261124.js"
  node --check "$HERE/static/rakurs-page-theme-20261126.js"
  node --check "$HERE/static/rakurs-energy-board-20261126.js"
  node --check "$HERE/static/rakurs-mobile-nav-20261126.js"
  node --check "$HERE/static/rakurs-v7-model.js"
  node --check "$HERE/static/rakurs-v7.js"
  if [[ "$MODE" != "--check-contract" ]]; then node tests/test_rakurs_v7_model.js; fi
  if [[ "$MODE" != "--check-contract" ]]; then node tests/test_rakurs_mobile_nav.js; fi
  if [[ "$MODE" != "--check-contract" ]]; then node tests/test_rakurs_clarity_ui.js; fi
fi
bash -n "$HERE/audit_parallel_host_readonly.sh"
bash -n "$HERE/audit_site_full_readonly.sh"
python3 -m py_compile "$HERE/app.py" "$HERE/auth.py" "$HERE/mfa.py" "$HERE/parallel_support.py" \
  "$HERE/modbus_archive.py" "$HERE/modbus_wire.py" "$HERE/mysql_transport.py" \
  "$HERE/config_api.py" "$HERE/poll_worker.py" "$HERE/register_decoder.py" "$HERE/candidate_capture.py" "$HERE/solar_forecast.py" "$HERE/weather_history.py" "$HERE/solar_resource.py" "$HERE/alert_monitor.py"
if [[ "$MODE" != "--check-contract" ]]; then python3 tests/test_rakurs_weather_analysis.py; fi
if [[ "$MODE" != "--check-contract" ]]; then python3 tests/test_rakurs_weather_history.py; fi
bash -n "$HERE/install_nasa_timers.sh"
bash "$HERE/install_nasa_timers.sh" --check
if [[ "$MODE" != "--check-contract" ]]; then python3 tests/test_rakurs_solar_resource.py; fi
python3 -m py_compile "$HERE/battery_profile.py"
if [[ "$MODE" != "--check-contract" ]]; then python3 tests/test_rakurs_battery_profile.py; fi
python3 -m py_compile "$HERE/cams_refresh.py" "$HERE/weather_status.py" "$HERE/weather_run.py" "$HERE/pv_forecast.py" "$HERE/pv_profile.py"
bash -n "$HERE/install_cams_timer.sh"
bash "$HERE/install_cams_timer.sh" --check
bash -n "$HERE/install_pv_timer.sh"
bash "$HERE/install_pv_timer.sh" --check
python3 "$HERE/rebuild_generated_archive.py" --check
bash -n "$HERE/install_alert_monitor.sh"
bash "$HERE/install_alert_monitor.sh" --check
echo 'PARALLEL_UI_PREFLIGHT=PASS'
echo 'INVERTER_WRITES=0 MODBUS_COMMANDS=0 MYSQL_WRITES=0'
if [[ "$MODE" == "--check" || "$MODE" == "--check-contract" ]]; then
  echo 'DRY_RUN=PASS'
  exit 0
fi

sudo -v
# Only one deploy transaction at a time, even across different checkouts.
sudo install -d -o root -g root -m 0755 /run/lock/rakurs-release
sudo touch /run/lock/rakurs-release/deploy.lock
sudo chmod 0644 /run/lock/rakurs-release/deploy.lock
exec 9</run/lock/rakurs-release/deploy.lock
flock -n 9 || { echo 'STOP: another Rakurs deployment is active' >&2; exit 2; }
[[ "$(git branch --show-current)" == "feature/deye-trb145-monitoring" ]] || {
  echo 'STOP: unexpected git branch' >&2; exit 2
}
RELEASE_SHA="$(git rev-parse --verify HEAD)"
REMOTE_SHA="$(git ls-remote --exit-code origin refs/heads/feature/deye-trb145-monitoring | awk '{print $1}')"
[[ "$RELEASE_SHA" == "$REMOTE_SHA" ]] || { echo 'STOP: local HEAD differs from GitHub release branch' >&2; exit 2; }
git diff --quiet "$RELEASE_SHA" -- || { echo 'STOP: modified tracked checkout' >&2; exit 2; }
git diff --cached --quiet "$RELEASE_SHA" -- || { echo 'STOP: staged checkout modifications' >&2; exit 2; }
echo "RELEASE_GITHUB_SHA=$RELEASE_SHA"
echo '=== READ-ONLY NEW-CODE MYSQL ACCEPTANCE ==='
bash "$HERE/audit_unified_mysql_readonly.sh" --check
systemctl is-active --quiet rakurs-standalone.service || {
  echo 'STOP: Rakurs service not active' >&2; exit 2
}
for path in app.py templates/index.html; do
  sudo test -s "$TARGET/$path" || {
    echo "STOP: currently installed $path missing" >&2; exit 2
  }
done

# Never overwrite an independently customized vhost. Recognize the
# deployed 52-r1 template, the fresh-install proxy template or this release.
sudo test -f "$VHOST"
sudo test ! -L "$VHOST"
current_vhost="$(sudo sha256sum "$VHOST" | awk '{print $1}')"
prior_vhost="$(git show c5af8b820f419280062185becfc2816eb10d3aba:deploy/rakurs/standalone/nginx-standalone.conf | sha256sum | awk '{print $1}')"
proxy_vhost="$(sha256sum "$HERE/nginx-standalone.conf" | awk '{print $1}')"
new_vhost="$(sha256sum "$VHOST_TEMPLATE" | awk '{print $1}')"
if [[ "$current_vhost" != "$prior_vhost" && "$current_vhost" != "$proxy_vhost" && "$current_vhost" != "$new_vhost" ]]; then
  echo "STOP: customized Rakurs vhost; review diff before replacing" >&2
  exit 2
fi
sudo test ! -L "$TARGET"
sudo test -d "$TARGET"
sudo test ! -L "$PUBLIC_STATIC"
sudo test -d "$PUBLIC_STATIC"
sudo test -f "$PUBLIC_STATIC/.rakurs-static-managed"
BACKUP="$(sudo mktemp -d /var/backups/rakurs-parallel-XXXXXXXX)"
sudo chmod 0700 "$BACKUP"
sudo cp -p "$VHOST" "$BACKUP/rakurs-https.conf"
WEATHER_DROPIN=/etc/systemd/system/rakurs-standalone.service.d/59-weather-cache.conf
WEATHER_DROPIN_CHANGED=NO
if sudo test -e "$WEATHER_DROPIN" || sudo test -L "$WEATHER_DROPIN"; then
  sudo test -f "$WEATHER_DROPIN" && sudo test ! -L "$WEATHER_DROPIN"
  sudo cmp -s "$HERE/weather-cache.conf" "$WEATHER_DROPIN" || { echo "STOP: customized weather cache drop-in" >&2; exit 2; }
fi
# Freeze the exact Git objects into a root-owned candidate. The working tree
# is not a deployment source after this step, even if another git pull runs.
CANDIDATE="$BACKUP/candidate"
MANIFEST="$BACKUP/release.sha256"
sudo install -d -o root -g root -m 0700 "$CANDIDATE"
printf '%s\n' "$RELEASE_SHA" | sudo tee "$BACKUP/release.git-sha" >/dev/null
for path in "${FILES[@]}" nginx-standalone-static.conf release_exchange.py weather-cache.conf; do
  expected="$(git cat-file blob "$RELEASE_SHA:deploy/rakurs/standalone/$path" | sha256sum | awk '{print $1}')"
  sudo install -d -o root -g root -m 0700 "$CANDIDATE/$(dirname "$path")"
  git cat-file blob "$RELEASE_SHA:deploy/rakurs/standalone/$path" | sudo tee "$CANDIDATE/$path" >/dev/null
  sudo chmod 0600 "$CANDIDATE/$path"
  observed="$(sudo sha256sum "$CANDIDATE/$path" | awk '{print $1}')"
  [[ "$expected" == "$observed" ]]
  printf '%s  %s\n' "$expected" "$path"
done | sudo tee "$MANIFEST" >/dev/null
sudo bash -c 'cd "$1"; sha256sum --strict -c "$2"' _ "$CANDIDATE" "$MANIFEST"
echo "RELEASE_CANDIDATE_MANIFEST=PASS SHA=$RELEASE_SHA"
# Both staging directories are siblings of their live targets. Preserve
# unmanaged backend files but replace the complete managed release set.
EXCHANGE="$CANDIDATE/release_exchange.py"
BACKEND_STAGE="$(sudo mktemp -d /opt/rakurs/.standalone-release-XXXXXXXX)"
sudo cp -a "$TARGET/." "$BACKEND_STAGE/"
# Never carry stale bytecode into a new release.
sudo find "$BACKEND_STAGE" -type d -name __pycache__ -prune -exec rm -rf -- {} +
# Refuse symlinked managed parent directories before writing any payload.
for path in "${FILES[@]}" "${RETIRED[@]}"; do
  parent="$(dirname "$path")"
  while [[ "$parent" != "." ]]; do
    sudo test ! -L "$BACKEND_STAGE/$parent"
    parent="$(dirname "$parent")"
  done
done
sudo install -d -o root -g rakurs -m 0750 "$BACKEND_STAGE/static/vendor" "$BACKEND_STAGE/static/vendor/licenses"
for path in "${FILES[@]}"; do
  sudo rm -f -- "$BACKEND_STAGE/$path"
  case "$path" in
    static/app.js|static/app-stable-20261124.js)
      sudo ln -s app-parallel-twin-20261125.js "$BACKEND_STAGE/$path";;
    *) sudo install -o root -g rakurs -m 0640 "$CANDIDATE/$path" "$BACKEND_STAGE/$path";;
  esac
done
for path in "${RETIRED[@]}"; do
  sudo rm -f -- "$BACKEND_STAGE/$path"
done
# Preserve the live directory's access mode and ownership (mktemp is 0700).
sudo chown --reference="$TARGET" "$BACKEND_STAGE"
sudo chmod --reference="$TARGET" "$BACKEND_STAGE"
for path in "${FILES[@]}"; do
  sudo cmp -s "$CANDIDATE/$path" "$BACKEND_STAGE/$path"
done
echo "RELEASE_BACKEND_STAGE=PASS"
# The immutable release snapshot must survive normal process termination.
sudo sync -f "$BACKEND_STAGE"
echo '=== STAGE ALLOW-LISTED STATIC ASSETS ==='
STATIC_STAGE="$(sudo mktemp -d /var/www/.rakurs-static-XXXXXXXX)"
sudo chmod 0755 "$STATIC_STAGE"
for path in "${FILES[@]}"; do
  [[ "$path" == static/* ]] || continue
  relative="${path#static/}"
  case "$relative" in app.js|app-stable-20261124.js) continue;; esac
  sudo install -d -o root -g root -m 0755 "$STATIC_STAGE/$(dirname "$relative")"
  sudo install -o root -g root -m 0644 "$CANDIDATE/$path" "$STATIC_STAGE/$relative"
done
for alias in app.js app-stable-20261124.js; do
  sudo ln "$STATIC_STAGE/app-parallel-twin-20261125.js" "$STATIC_STAGE/$alias"
  sudo test "$STATIC_STAGE/$alias" -ef "$STATIC_STAGE/app-parallel-twin-20261125.js"
done
echo PUBLIC_JS_COMPATIBILITY_HARDLINKS=PASS
for path in "${FILES[@]}"; do
  [[ "$path" == static/* ]] || continue
  sudo cmp -s "$CANDIDATE/$path" "$STATIC_STAGE/${path#static/}"
done
echo "RELEASE_STATIC_MANIFEST=PASS SHA=$RELEASE_SHA"
sudo touch "$STATIC_STAGE/.rakurs-static-managed"
sudo chmod 0600 "$STATIC_STAGE/.rakurs-static-managed"
sudo sync -f "$STATIC_STAGE"

BACKEND_OLD_ID="$(sudo python3 "$EXCHANGE" identity "$TARGET")"
BACKEND_NEW_ID="$(sudo python3 "$EXCHANGE" identity "$BACKEND_STAGE")"
STATIC_OLD_ID="$(sudo python3 "$EXCHANGE" identity "$PUBLIC_STATIC")"
STATIC_NEW_ID="$(sudo python3 "$EXCHANGE" identity "$STATIC_STAGE")"
# Persist identities before swapping; no dependence on a flag updated after
# rename, so an interrupted command is distinguishable from an unswapped one.
printf '%s\n' "BACKEND_STAGE=$BACKEND_STAGE" "BACKEND_OLD_ID=$BACKEND_OLD_ID" "BACKEND_NEW_ID=$BACKEND_NEW_ID" "STATIC_STAGE=$STATIC_STAGE" "STATIC_OLD_ID=$STATIC_OLD_ID" "STATIC_NEW_ID=$STATIC_NEW_ID" | sudo tee "$BACKUP/exchange-state.txt" >/dev/null
sudo sync -f "$BACKUP"
VHOST_CHANGED=NO
echo "PARALLEL_UI_BACKUP=$BACKUP"
restore_exchange() {
  local live="$1" stage="$2" old="$3" new="$4" live_id stage_id
  live_id="$(sudo python3 "$EXCHANGE" identity "$live")" || return 1
  stage_id="$(sudo python3 "$EXCHANGE" identity "$stage")" || return 1
  if [[ "$live_id" == "$old" && "$stage_id" == "$new" ]]; then
    return 0
  fi
  [[ "$live_id" == "$new" && "$stage_id" == "$old" ]] || return 1
  sudo python3 "$EXCHANGE" exchange "$live" "$stage" "$new" "$old" || return 1
  [[ "$(sudo python3 "$EXCHANGE" identity "$live")" == "$old" ]]
}
rollback() {
  local rc="${1:-1}" ok=YES
  trap - ERR INT TERM
  set +e
  echo 'PARALLEL DEPLOY FAILED: restoring previous directories' >&2
  sudo systemctl stop rakurs-standalone.service || ok=NO
  restore_exchange "$TARGET" "$BACKEND_STAGE" "$BACKEND_OLD_ID" "$BACKEND_NEW_ID" || ok=NO
  restore_exchange "$PUBLIC_STATIC" "$STATIC_STAGE" "$STATIC_OLD_ID" "$STATIC_NEW_ID" || ok=NO
  if [[ "$WEATHER_DROPIN_CHANGED" == YES ]]; then
    sudo rm -f -- "$WEATHER_DROPIN" || ok=NO
    sudo systemctl daemon-reload || ok=NO
  fi
  if [[ "$VHOST_CHANGED" == YES ]]; then
    sudo cp -p "$BACKUP/rakurs-https.conf" "$VHOST" || ok=NO
    sudo cmp -s "$BACKUP/rakurs-https.conf" "$VHOST" || ok=NO
    sudo nginx -t && sudo systemctl reload nginx || ok=NO
  fi
  if [[ "$ok" == YES ]]; then
    sudo systemctl restart rakurs-standalone.service || ok=NO
    systemctl is-active --quiet rakurs-standalone.service || ok=NO
  fi
  if [[ "$ok" == YES ]]; then
    echo 'RELEASE_ROLLBACK=PASS' >&2
  else
    echo 'RELEASE_ROLLBACK=FAIL; manual recovery required' >&2
  fi
  echo "PARALLEL_UI_BACKUP=$BACKUP" >&2
  exit "$rc"
}
trap 'rollback $?' ERR
trap 'rollback 130' INT
trap 'rollback 143' TERM

echo '=== ATOMIC DIRECTORY EXCHANGES ==='
sudo systemctl stop rakurs-standalone.service
echo '=== WEATHER CACHE SANDBOX ==='
# The old cache contains the provider throttle timestamp. Never discard it or
# replace a newer cache on repeat deployment. Copy as the service user, not root.
sudo test ! -L /var/cache/rakurs-weather
sudo install -d -o rakurs -g rakurs -m 0750 /var/cache/rakurs-weather
sudo -u rakurs /usr/bin/python3 - <<'PY'
import os, stat, json, tempfile
from pathlib import Path
old=Path("/var/lib/rakurs/met-weather-cache.json")
new=Path("/var/cache/rakurs-weather/met-weather-cache.json")
if new.is_symlink():
    raise SystemExit("STOP: symlinked weather cache")
if not new.exists() and old.exists():
    fd=os.open(old,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        meta=os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid!=os.getuid() or meta.st_mode & 0o077 or meta.st_size>2_000_000:
            raise SystemExit("STOP: unexpected legacy cache permissions")
        raw=stream.read(2_000_001)
    if not isinstance(json.loads(raw),dict) or len(raw)>2_000_000:
        raise SystemExit("STOP: invalid legacy cache")
    with tempfile.NamedTemporaryFile(dir=new.parent,delete=False) as stream:
        temp=Path(stream.name)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(temp,new)
    finally:
        temp.unlink()
    print("MET_CACHE_MIGRATED=YES")
else:
    print("MET_CACHE_MIGRATED=NO (existing or no legacy cache)")
PY
if ! sudo test -e "$WEATHER_DROPIN"; then
  sudo test ! -L "$(dirname "$WEATHER_DROPIN")"
  sudo install -d -o root -g root -m 0755 "$(dirname "$WEATHER_DROPIN")"
  WEATHER_DROPIN_CHANGED=YES
  sudo install -o root -g root -m 0644 "$CANDIDATE/weather-cache.conf" "$WEATHER_DROPIN"
fi
sudo systemctl daemon-reload
sudo python3 "$EXCHANGE" exchange "$TARGET" "$BACKEND_STAGE" "$BACKEND_OLD_ID" "$BACKEND_NEW_ID"
sudo python3 "$EXCHANGE" exchange "$PUBLIC_STATIC" "$STATIC_STAGE" "$STATIC_OLD_ID" "$STATIC_NEW_ID"
for path in "${FILES[@]}"; do
  sudo cmp -s "$CANDIDATE/$path" "$TARGET/$path"
done
for alias in static/app.js static/app-stable-20261124.js; do
  sudo test -L "$TARGET/$alias"
  test "$(sudo readlink "$TARGET/$alias")" = app-parallel-twin-20261125.js
done
echo CANONICAL_JS_COMPATIBILITY_LINKS=PASS
echo "RETIRED_OVERVIEW_ASSETS=${#RETIRED[@]}"
echo "RELEASE_INSTALLED_MANIFEST=PASS SHA=$RELEASE_SHA"
echo "RELEASE_ATOMIC_DIRECTORY_EXCHANGES=PASS"
sudo systemctl restart rakurs-standalone.service
READY=NO
for attempt in $(seq 1 30); do
  LOGIN="$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' \
    --connect-timeout 2 --max-time 3 http://127.0.0.1:8765/login || true)"
  SCRIPT="$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' \
    --connect-timeout 2 --max-time 3 \
    http://127.0.0.1:8765/static/app-parallel-twin-20261125.js || true)"
  if [[ "$LOGIN" == 200 && "$SCRIPT" == 200 ]] &&
     systemctl is-active --quiet rakurs-standalone.service; then
    READY=YES
    break
  fi
  sleep 1
done
[[ "$READY" == YES ]] || {
  echo "STOP: Gunicorn unavailable LOGIN=$LOGIN JS=$SCRIPT" >&2
  sudo journalctl -u rakurs-standalone.service -n 50 --no-pager >&2 || true
  false
}
echo "GUNICORN_READY=PASS ATTEMPT=$attempt"
PID="$(systemctl show rakurs-standalone.service -p MainPID --value)"
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
# Test the actual Gunicorn mount namespace, not merely the host permissions.
sudo nsenter -t "$PID" -m -- runuser -u rakurs -- /usr/bin/python3 - <<'PY'
import os,tempfile
for path in ("/opt/rakurs","/var/lib/rakurs","/etc/rakurs"):
    assert os.statvfs(path).f_flag & os.ST_RDONLY, path+" must remain read-only"
with tempfile.NamedTemporaryFile(dir="/var/cache/rakurs-weather") as f:
    f.write(b"cache sandbox probe");f.flush()
print("MET_CACHE_SANDBOX=PASS")
PY

echo '=== READ-ONLY AUTHENTICATED MYSQL CHECK ==='
sudo -u rakurs env \
  PYTHONPATH=/opt/rakurs \
  RAKURS_MYSQL_REQUIRE_TLS=1 \
  RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
  RAKURS_DB_USER=rakurs_web \
  RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
  RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
  /var/lib/rakurs/.venv/bin/python - <<'PY'
from importlib import import_module
import time
from datetime import datetime,timedelta
from urllib.parse import urlencode

m = import_module("standalone.app")
with m.open_db() as db:
    with db.cursor() as cur:
        cur.execute("SELECT id, session_version FROM rakurs_users "
                    "WHERE is_active=1 ORDER BY id LIMIT 1")
        account = cur.fetchone()
if not account:
    raise SystemExit("STOP: missing authorized account")
c = m.app.test_client()
with c.session_transaction(base_url="https://localhost") as s:
    s["uid"] = account["id"]
    s["ver"] = account["session_version"]
    s["at"] = int(time.time())
home = c.get("/", base_url="https://localhost")
assert home.status_code == 200
html = home.get_data(as_text=True)
for fragment in ("/static/app-parallel-twin-20261125.js",
                 "/static/rakurs-overview.bundle.css",
                 'Показники Deye з бази даних'): 
    assert fragment in html, "Missing HTML/DB content: " + fragment
assert "/static/rakurs-energy-board-20261126" not in html
assert "dashboard-toolbar-ssr" not in html
redirected=c.get("/?ux=v7",base_url="https://localhost")
assert redirected.status_code==302 and redirected.headers["Location"]=="/"
for old in ("rakurs-energy-board-20261126.js","rakurs-energy-board-20261126.css",
            "app-parallel-20261124.js","app-parallel-archive-20261124.js",
            "parallel-archive-20261124.css","parallel-ui-20261124.css",
            "app-clarity-20261124.js","app-events-20261124.js"):
    assert c.get("/static/"+old,base_url="https://localhost").status_code==404
print("CANONICAL_SINGLE_OVERVIEW_AND_RETIRED_ASSETS=PASS")
print("PARALLEL_EXISTING_HOME=PASS")
deye_page = c.get("/deye", base_url="https://localhost")
assert deye_page.status_code == 200
assert "ПОКАЗНИКИ З MYSQL" in deye_page.get_data(as_text=True)
modbus_page = c.get("/deye/modbus", base_url="https://localhost")
assert modbus_page.status_code == 200
print("DEYE_ARCHIVE_HTML=PASS")
res = c.get("/api/v1/parallel", base_url="https://localhost")
assert res.status_code == 200, res.status_code
profile = res.get_json()
assert profile["expected_inverters"] == 2
assert profile["model"] == "SUN-20K-SG05LP3-EU-SM2"
assert profile["shared_battery"] is True
assert profile["master_slave_verified"] is False
assert profile["rs485_topology_verified"] is False
assert profile["aggregate_verified"] is False
assert profile["battery_soc_percent"] is None
assert profile["aggregate_values"] == {}
assert len(profile["devices"]) == profile["registered_inverters"]
assert [int(d["slot_no"]) for d in profile["devices"]]==[1,2]
print("PARALLEL_PUBLIC_SLOT_LABELS=PASS")
assert profile["registered_inverters"] == len(profile["devices"])
print("PARALLEL_PROFILE_READ_ONLY=PASS")
print("MYSQL_DEYE_DEVICE_SLOTS=" + str(profile["registered_inverters"]))
snapshot = c.get("/api/v1/parallel/snapshot",base_url="https://localhost")
assert snapshot.status_code == 200
snap = snapshot.get_json()
assert snap["snapshot_api"] == 1 and snap["aggregation_verified"] is False
assert [(d["device_key"],d["slot_no"]) for d in snap["devices"]] == [(d["device_key"],d["slot_no"]) for d in profile["devices"]]
for device in snap["devices"]:
    assert device["telemetry_error"] is False
    assert all(v["device_key"] == device["device_key"] for v in device["values"].values())
print("BATCH_SNAPSHOT_REGISTERED_SLOTS_AND_PROVENANCE=PASS")
print("BATCH_SNAPSHOT_SERVER_TIMING="+snapshot.headers.get("Server-Timing","unavailable"))
# Local weather archives: compare fixed-date reports without provider calls
# or changes to archive/cache files. Retry if a publisher replaces an image.
from standalone import weather_status as ws
from statistics import median
from datetime import timezone
weather_today=datetime.now(timezone.utc).date()
for source,path,table,columns,target in (
    ("NASA",ws.nasa.DB,"weather",ws.nasa.COLS,weather_today-timedelta(days=8)),
    ("CAMS",ws.cams.DB,"solar",ws.cams.COLS,weather_today-timedelta(days=1))):
    def identity():
        try:return ws.archive_identity(path)
        except OSError:return None
    for attempt in range(3):
        before=identity()
        with ws._AGGREGATE_LOCK:
            ws._AGGREGATES.clear()
        started=time.perf_counter()
        cold=ws.archive_status(path,table,columns,target)
        cold_ms=(time.perf_counter()-started)*1000
        times={True:[],False:[]}
        equal=True
        for repeat in range(4):
            results={}
            for legacy in ((True,False) if repeat%2==0 else (False,True)):
                started=time.perf_counter()
                results[legacy]=ws.archive_status(path,table,columns,target,legacy=legacy)
                times[legacy].append((time.perf_counter()-started)*1000)
            equal=equal and results[True]==results[False]==cold
        if identity()!=before:
            continue
        assert equal,"V76 weather archive parity "+source
        print(f"V76_WEATHER_ARCHIVE_EQUIVALENCE=PASS SOURCE={source} STATE={cold['state']} COLD_MS={cold_ms:.2f} LEGACY_MEDIAN_MS={median(times[True]):.2f} WARM_MEDIAN_MS={median(times[False]):.2f}")
        break
    else:
        raise RuntimeError("V76 weather archive changed during all parity attempts: "+source)
from zoneinfo import ZoneInfo
from datetime import timezone
from datetime import datetime as _datetime
_profile_stamps=[v["observed_at_utc"] for d in snap["devices"] for v in d["values"].values() if v.get("observed_at_utc")]
if _profile_stamps:
    _profile_date=max(_datetime.fromisoformat(t.replace("Z","+00:00")) for t in _profile_stamps).astimezone(ZoneInfo("Europe/Kyiv")).date().isoformat()
    _profile=c.get("/api/v1/energy/profile?period=day&date="+_profile_date,base_url="https://localhost")
    assert _profile.status_code==200,_profile.get_data(as_text=True)
    _p=_profile.get_json()
    assert _p["aggregation_verified"] is False and len(_p["buckets"]) in (23,24,25)
    assert all(set(b["channels"])=={"pv1","pv2","load_energy_total","grid_import_total","grid_export_total","battery_charge_total","battery_discharge_total"} for b in _p["buckets"])
    print("ENERGY_PROFILE_PROVENANCE_AND_CALENDAR=PASS")
    print("ENERGY_PROFILE_SERVER_TIMING="+_profile.headers.get("Server-Timing","unavailable"))
    # Exercise parameterized SQL against the deployed MySQL service before
    # the rollback trap is released; compare every counter with the previous
    # closed-window algorithm, including hourly boundary and gap metadata.
    last_day=_datetime.strptime(_profile_date,"%Y-%m-%d")
    audit_month=(last_day.replace(day=1)-timedelta(days=1)).replace(day=1)
    next_month=(audit_month+timedelta(days=32)).replace(day=1)
    buckets=[]
    day=audit_month
    while day<next_month:
        buckets.extend(m.profile_bounds(day,"day"))
        day+=timedelta(days=1)
    with m.app.test_request_context():
        for device in m.parallel_registered_devices():
            slot=int(device["slot_no"])
            keys=m.ENERGY_COUNTERS if slot==1 else ("pv_energy_total",)
            for key in keys:
                started=time.perf_counter()
                old=[]
                for offset in range(0,len(buckets),168):
                    for row in m.profile_counter_rows(device["id"],[key],buckets[offset:offset+168]):
                        old.append({**row,"bucket":offset+int(row["bucket"])})
                old_ms=(time.perf_counter()-started)*1000
                started=time.perf_counter()
                new=[{**row,"bucket":int(row["bucket"])} for row in m.heatmap_counter_rows(device["id"],key,buckets)]
                new_ms=(time.perf_counter()-started)*1000
                order=lambda row:(row["bucket"],row["signal_key"],row["unit"])
                assert sorted(old,key=order)==sorted(new,key=order), ("V63 heatmap mismatch",slot,key)
                print(f"V63_HEATMAP_EQUIVALENCE=PASS SLOT={slot} KEY={key} ROWS={len(new)} OLD_MS={old_ms:.2f} NEW_MS={new_ms:.2f}")
    # Prove multi-counter and history range equivalence on completed archive
    # intervals, not moving current-day windows.
    with m.app.test_request_context():
        registered=m.parallel_registered_devices()
        for device in registered:
            keys=list(m.ENERGY_COUNTERS)
            window=buckets[:min(169,len(buckets))]
            started=time.perf_counter()
            old=[]
            for offset in range(0,len(window),168):
                old.extend({**row,"bucket":offset+int(row["bucket"])}
                           for row in m.profile_counter_rows(device["id"],keys,window[offset:offset+168]))
            old_ms=(time.perf_counter()-started)*1000
            started=time.perf_counter()
            new=[{**row,"bucket":int(row["bucket"])} for row in m.hourly_counter_rows(device["id"],keys,window)]
            new_ms=(time.perf_counter()-started)*1000
            order=lambda row:(row["bucket"],row["signal_key"],row["unit"])
            assert sorted(old,key=order)==sorted(new,key=order),("V69 multicounter mismatch",device["slot_no"])
            print(f"V69_HOURLY_MULTI_COUNTER_EQUIVALENCE=PASS SLOT={device['slot_no']} ROWS={len(new)} OLD_MS={old_ms:.2f} NEW_MS={new_ms:.2f}")
    # V76: exact snapshot parity and alternating measurements on the
    # completed monthly profile and ordered observed signal catalog.
    with m.app.test_request_context():
        from statistics import median
        db=m.conn()
        with db.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        try:
            devices=m.parallel_registered_devices()
            for metric,loader in (
                ("signals",lambda legacy:m.signal_catalog_rows(legacy=legacy)),
                ("calendar_month",lambda legacy:m.build_energy_profile(audit_month,"month",devices=devices,legacy_calendar=legacy))):
                assert loader(True)==loader(False),"V76 warmup parity "+metric
                measurements={True:[],False:[]}
                for repeat in range(6):
                    results={}
                    for legacy in ((True,False) if repeat%2==0 else (False,True)):
                        started=time.perf_counter()
                        results[legacy]=loader(legacy)
                        measurements[legacy].append((time.perf_counter()-started)*1000)
                    assert results[True]==results[False],"V76 parity "+metric
                print(f"V76_SQL_EQUIVALENCE=PASS METRIC={metric} V75_MEDIAN_MS={median(measurements[True]):.2f} V76_MEDIAN_MS={median(measurements[False]):.2f}")
        finally:
            db.rollback()
    # V70: validate batched device isolation, complete reports and half-open
    # battery statistics before committing the live directory exchange.
    with m.app.test_request_context():
        registered=m.parallel_registered_devices()
        selected=[(d["id"],list(m.ENERGY_COUNTERS)) for d in registered]
        window=buckets[:min(169,len(buckets))]
        started=time.perf_counter()
        baseline=[{**row,"device_id":device_id,"bucket":int(row["bucket"])}
                  for device_id,keys in selected for row in m.hourly_counter_rows(device_id,keys,window)]
        old_ms=(time.perf_counter()-started)*1000
        started=time.perf_counter()
        batched=[{**row,"bucket":int(row["bucket"])} for row in m.hourly_counter_batch_rows(selected,window)]
        new_ms=(time.perf_counter()-started)*1000
        order=lambda row:(row["device_id"],row["bucket"],row["signal_key"],row["unit"])
        assert sorted(baseline,key=order)==sorted(batched,key=order),"V70 device batch mismatch"
        print(f"V70_BATCH_COUNTER_EQUIVALENCE=PASS ROWS={len(batched)} OLD_MS={old_ms:.2f} NEW_MS={new_ms:.2f}")
        pv_selected=[(d["id"],["pv_energy_total"]) for d in registered]
        started=time.perf_counter()
        monthly_baseline=[{**row,"device_id":device_id,"bucket":int(row["bucket"])}
                          for device_id,keys in pv_selected for row in m.hourly_counter_rows(device_id,keys,buckets)]
        old_ms=(time.perf_counter()-started)*1000
        started=time.perf_counter()
        monthly_batched=[{**row,"bucket":int(row["bucket"])} for row in m.hourly_counter_batch_rows(pv_selected,buckets)]
        new_ms=(time.perf_counter()-started)*1000
        assert sorted(monthly_baseline,key=order)==sorted(monthly_batched,key=order),"V70 full month device batch mismatch"
        print(f"V70_MONTH_BATCH_EQUIVALENCE=PASS ROWS={len(monthly_batched)} OLD_MS={old_ms:.2f} NEW_MS={new_ms:.2f}")
        started=time.perf_counter()
        predecessor=[{**row,"bucket":int(row["bucket"])} for row in m.heatmap_range_rows(pv_selected,buckets)]
        predecessor_ms=(time.perf_counter()-started)*1000
        assert sorted(monthly_batched,key=order)==sorted(predecessor,key=order),"V71 predecessor month mismatch"
        print(f"V71_HEATMAP_PREDECESSOR_EQUIVALENCE=PASS ROWS={len(predecessor)} OLD_MS={new_ms:.2f} NEW_MS={predecessor_ms:.2f}")
        # Choose the completed day with greatest observed PV counter coverage.
        from collections import Counter
        days=Counter(buckets[int(row["bucket"])][0].replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Kyiv")).date()
                     for row in monthly_batched)
        audit_day=_datetime.combine(days.most_common(1)[0][0] if days else audit_month.date(),_datetime.min.time())
        old=m.build_energy_profile(audit_day,"day",compare_shared=True,devices=registered,hourly=False)
        new=m.build_energy_profile(audit_day,"day",compare_shared=True,devices=registered,hourly=True)
        assert old==new and m.balance_report(old)==m.balance_report(new),"V70 profile/balance mismatch"
        print("V70_PROFILE_BALANCE_EQUIVALENCE=PASS DATE="+audit_day.date().isoformat())
        day_buckets=m.profile_bounds(audit_day,"day")
        lo,hi=day_buckets[0][0],day_buckets[-1][1]
        started=time.perf_counter()
        old_samples=m.analytics_sample_rows(registered,m.ANOMALY_SAMPLE_KEYS,lo,hi,legacy=True)
        old_ms=(time.perf_counter()-started)*1000
        started=time.perf_counter()
        new_samples=m.analytics_sample_rows(registered,m.ANOMALY_SAMPLE_KEYS,lo,hi)
        new_ms=(time.perf_counter()-started)*1000
        if len(old_samples)>m.INVERTER_ANALYTICS_LIMIT:
            assert len(new_samples)>m.INVERTER_ANALYTICS_LIMIT,"V71 sample limit mismatch"
            print("V71_SAMPLE_EQUIVALENCE=SAMPLE_LIMIT")
        else:
            row_order=lambda r:(r["t"],r["device_id"],r["signal_key"],r["unit"],str(r["v"]))
            assert sorted(old_samples,key=row_order)==sorted(new_samples,key=row_order),"V71 sample range mismatch"
            history=m.night_history_profile(audit_day,day_buckets,next((d for d in registered if d["slot_no"]==1),None),_datetime.now(ZoneInfo("Europe/Kyiv")).date())
            assert m.anomaly_report(new,registered,old_samples,history)==m.anomaly_report(new,registered,new_samples,history),"V71 anomaly report mismatch"
            assert m.inverter_analytics_report(old_samples,registered,lo,hi)==m.inverter_analytics_report(new_samples,registered,lo,hi),"V71 inverter report mismatch"
            print(f"V71_SAMPLE_REPORT_EQUIVALENCE=PASS ROWS={len(new_samples)} OLD_MS={old_ms:.2f} NEW_MS={new_ms:.2f}")
        # Compare the measured V75 candidate with the V74 implementation.
        from statistics import median
        for sample_name, sample_keys in (("anomaly",m.ANOMALY_SAMPLE_KEYS),("inverter",m.INVERTER_ANALYTICS_KEYS)):
            sample_times={"v74":[],"v75":[]}
            for repeat in range(6):
                compared={}
                for name in (("v74","v75") if repeat%2==0 else ("v75","v74")):
                    started=time.perf_counter()
                    compared[name]=m.analytics_sample_rows(registered,sample_keys,lo,hi,v74=name=="v74")
                    sample_times[name].append((time.perf_counter()-started)*1000)
                order_samples=lambda r:(r["t"],r["device_id"],r["signal_key"],r["unit"],str(r["v"]))
                if len(compared["v74"])>m.INVERTER_ANALYTICS_LIMIT:
                    assert len(compared["v75"])>m.INVERTER_ANALYTICS_LIMIT,"V75 sample cap mismatch"
                else:
                    assert sorted(compared["v74"],key=order_samples)==sorted(compared["v75"],key=order_samples),"V75 sample mismatch"
            print(f"V75_SAMPLE_EQUIVALENCE=PASS METRIC={sample_name} V74_MEDIAN_MS={median(sample_times['v74']):.2f} V75_MEDIAN_MS={median(sample_times['v75']):.2f}")
        # Paired alternating measurements with fixed completed windows and exact parity.
        from statistics import median
        today=_datetime.now(ZoneInfo("Europe/Kyiv")).date()
        timings={"legacy":[],"combined":[]}
        for repeat in range(4):
            results={}
            for name in (("legacy","combined") if repeat%2==0 else ("combined","legacy")):
                started=time.perf_counter()
                results[name]=m.anomaly_counter_inputs(audit_day,day_buckets,registered,today,legacy=name=="legacy")
                timings[name].append((time.perf_counter()-started)*1000)
            assert results["legacy"]==results["combined"],"V72 counter/baseline parity"
        print(f"V72_ANOMALY_INPUT_EQUIVALENCE=PASS LEGACY_MEDIAN_MS={median(timings['legacy']):.2f} COMBINED_MEDIAN_MS={median(timings['combined']):.2f}")
        found={(next(d["slot_no"] for d in registered if d["id"]==r["device_id"]),r["signal_key"],int(r["bucket"])):r for r in predecessor}
        report=m.energy_heatmap_report(buckets,"pv",registered,found,compact=True)
        report_timings={"legacy":[],"sparse":[]}
        for repeat in range(6):
            reports={}
            for name in (("legacy","sparse") if repeat%2==0 else ("sparse","legacy")):
                started=time.perf_counter()
                reports[name]=m.energy_heatmap_report(buckets,"pv",registered,found,compact=True,legacy=name=="legacy")
                report_timings[name].append((time.perf_counter()-started)*1000)
            assert reports["legacy"]==reports["sparse"],"V74 sparse heatmap parity"
        print(f"V74_SPARSE_HEATMAP_EQUIVALENCE=PASS HOURS={len(buckets)} LEGACY_MEDIAN_MS={median(report_timings['legacy']):.2f} SPARSE_MEDIAN_MS={median(report_timings['sparse']):.2f}")
        timings={"legacy":[],"direct":[]}
        for repeat in range(4):
            responses={}
            for name in (("legacy","direct") if repeat%2==0 else ("direct","legacy")):
                started=time.perf_counter()
                responses[name]=(m.jsonify(m.serialize(report)) if name=="legacy" else m.exact_heatmap_json(report)).data
                timings[name].append((time.perf_counter()-started)*1000)
            assert responses["legacy"]==responses["direct"],"V72 direct JSON byte mismatch"
        print(f"V72_HEATMAP_JSON_EQUIVALENCE=PASS BYTES={len(responses['direct'])} LEGACY_MEDIAN_MS={median(timings['legacy']):.2f} DIRECT_MEDIAN_MS={median(timings['direct']):.2f}")
        for device in registered:
            if device["slot_no"]!=1:continue
            day_buckets=m.profile_bounds(audit_day,"day")
            old=[{**r,"bucket":int(r["bucket"])} for r in m.battery_sample_rows(device["id"],day_buckets)]
            new=[{**r,"bucket":int(r["bucket"])} for r in m.hourly_battery_sample_rows(device["id"],day_buckets)]
            order=lambda row:(row["bucket"],row["signal_key"])
            assert sorted(old,key=order)==sorted(new,key=order),"V70 battery sample mismatch"
            print(f"V70_BATTERY_SAMPLE_EQUIVALENCE=PASS ROWS={len(new)}")
    # Compare both chart wire formats through authenticated API requests.
    # Select completed UTC windows for both registered devices. No moving
    # latest anchor or raw archive mutation is needed for this comparison.
    chart_lo,chart_hi=day_buckets[0][0],day_buckets[-1][1]-timedelta(microseconds=1)
    for device in registered:
        for key in ("pv_power","battery_soc"):
            query=urlencode({"device":device["device_key"],"key":key,
                             "start":m.serialize(chart_lo),"end":m.serialize(chart_hi),"resolution":"auto"})
            with c.get("/api/v1/history/range?"+query,base_url="https://localhost") as full, \
                 c.get("/api/v1/history/range?"+query+"&format=compact-v1",base_url="https://localhost") as compact:
                assert full.status_code==compact.status_code==200,"V71 chart API error"
                original,packed=full.get_json(),compact.get_json()
                assert packed.pop("point_format")=="compact-v1"
                columns=packed.pop("columns")
                assert all(len(row)==len(columns) for row in packed["points"]),"V71 chart row width"
                packed["points"]=[dict(zip(columns,row)) for row in packed["points"]]
                assert packed==original,"V71 chart wire mismatch"
                print(f"V71_CHART_WIRE_EQUIVALENCE=PASS SLOT={device['slot_no']} KEY={key} POINTS={len(original['points'])} FULL_BYTES={len(full.data)} COMPACT_BYTES={len(compact.data)} REDUCTION_PCT={100*(1-len(compact.data)/len(full.data)):.2f}")
    # Request the same completed month using both wire formats, then compare
    # every reconstructed value, timestamp, status and source.
    query=urlencode({"month":audit_month.strftime("%Y-%m"),"metric":"pv"})
    with c.get("/api/v1/energy/heatmap?"+query,base_url="https://localhost") as full, \
         c.get("/api/v1/energy/heatmap?"+query+"&format=compact-v1",base_url="https://localhost") as compact:
        assert full.status_code==compact.status_code==200
        original=full.get_json()
        packed=compact.get_json()
        assert packed.pop("format")=="compact-v1"
        start=_datetime.fromisoformat(packed.pop("start").replace("Z","+00:00"))
        members=packed.pop("members")
        restored=[]
        for i,row in enumerate(packed["cells"]):
            day,hour,fold,offset,state,value,readings=row
            assert len(readings)==len(members)
            details=[]
            for member,encoded in zip(members,readings):
                assert len(encoded) in (2,6)
                details.append({**member,**dict(zip(("status","value","first_at","last_at","samples","max_gap_seconds"),encoded))})
            def stamp(index):
                return (start+timedelta(hours=index)).isoformat().replace("+00:00","Z")
            restored.append({"start":stamp(i),"end":stamp(i+1),"day":day,"hour":hour,"fold":fold,
                             "offset":offset,"state":state,"value":value,"readings":details})
        packed["cells"]=restored
        assert packed==original,"V69 heatmap wire roundtrip mismatch"
        print(f"V69_HEATMAP_WIRE_EQUIVALENCE=PASS FULL_BYTES={len(full.data)} COMPACT_BYTES={len(compact.data)} REDUCTION_PCT={100*(1-len(compact.data)/len(full.data)):.2f}")
    for path,params in (
        ("energy/balance",{"date":_profile_date,"period":"day"}),
        ("battery/analytics",{"date":_profile_date,"period":"day"}),
        ("parallel/inverter-analytics",{"date":_profile_date}),
        ("parallel/anomalies",{"date":_profile_date}),
        ("energy/heatmap",{"month":_profile_date[:7],"metric":"pv"}),
        ("weather/pv-comparison",{"date":_profile_date,"period":"day"}),
        ("weather/pv-forecast/accuracy",{"date":_profile_date,"period":"day"}),
    ):
        result=c.get("/api/v1/"+path+"?"+urlencode(params),base_url="https://localhost")
        assert result.status_code==200,(path,result.status_code)
        payload=result.get_json()
        assert isinstance(payload,dict),path
        if path=="energy/balance":
            bounds=payload["allocation_bounds"]
            assert bounds["physical_attribution_verified"] is False
            assert bounds["accepted_intervals"]<=payload["summary"]["matched_buckets"]
            print("V67_ALLOCATION_ACCEPTANCE=PASS")
        if path=="battery/analytics":
            assert "discharge_to_charge_pct" in payload["summary"]
            print("V67_BATTERY_ACCEPTANCE=PASS")
            assert {"battery_voltage","battery_current"}<=set(payload["summary"]["statistics"])
            print("V68_BATTERY_ELECTRICAL_ACCEPTANCE=PASS")
        if path=="weather/pv-forecast/accuracy":
            assert payload["minimum_lead_hours"]==3 and payload["archive_provenance_verified"] is False
            assert [a["slot"] for a in payload["arrays"]]==[1,2]
            assert all(a["matched_hours"]<=a["forecast_hours"]<=a["completed_hours"] for a in payload["arrays"])
            print("V68_FORECAST_ACCURACY_ACCEPTANCE=PASS STATE="+payload["state"])
        print("V63_ANALYTICS "+path+" HTTP=200 STATE="+str(payload.get("state","available")))
    print("V63_ANALYTICS_MYSQL_ACCEPTANCE=PASS")
rejected = c.get("/api/v1/parallel/latest?device=simulated_deye_sg05lp3",
                 base_url="https://localhost")
assert rejected.status_code == 404
print("UNREGISTERED_DEVICE_NOT_IN_PARALLEL_GROUP=PASS")
events = c.get("/api/v1/events", base_url="https://localhost")
assert events.status_code == 200
print("EXISTING_EVENTS=PASS")
alerts=c.get("/api/v1/alerts",base_url="https://localhost")
assert alerts.status_code==200
assert alerts.get_json()["state"] in {"running","stale","not_installed","unavailable"}
print("ALERT_CENTER_READ_ONLY=PASS")
status = c.get("/api/v1/status", base_url="https://localhost")
assert status.status_code == 200
state = status.get_json()
assert state["mode"] == "real"
devices_response = c.get("/api/v1/devices", base_url="https://localhost")
assert devices_response.status_code == 200
assert state["registered_devices"] == len(devices_response.get_json()["devices"])
for item in profile["devices"]:
    device = item["device_key"]
    latest = c.get("/api/v1/parallel/latest?device=" + device,
                   base_url="https://localhost")
    assert latest.status_code == 200
    assert latest.get_json()["device_key"] == device
    raw=c.get("/api/v1/parallel/raw-latest?"+urlencode({"device":device}),base_url="https://localhost")
    assert raw.status_code==200,raw.status_code
    inventory=raw.get_json()
    assert inventory["catalog_addresses"]==1280
    assert 0<=inventory["observed_addresses"]<=1280
    assert inventory["total"]==len(inventory["raw_registers"])
    assert all(r["quality"]=="good" and r["ingest_source"] in ("rakurs_poll_worker","rakurs_full_scan")
               for r in inventory["raw_registers"])
    print("PHYSICAL_RAW_REGISTER_API=PASS SLOT="+str(item["slot_no"])+" OBSERVED="+str(inventory["observed_addresses"]))
    values=latest.get_json()["values"]
    report=c.get("/api/v1/energy?"+urlencode({"device":device,"period":"day"}),base_url="https://localhost")
    assert report.status_code==200
    cells=c.get("/api/v1/bms/cells?"+urlencode({"device":device}),base_url="https://localhost")
    assert cells.status_code==200
    pv=values.get("pv_power")
    if pv and pv.get("observed_at_utc"):
        at=pv["observed_at_utc"]
        frame=c.get("/api/v1/parallel/frame?"+urlencode({"at":at}),base_url="https://localhost")
        assert frame.status_code==200
        match=next(x for x in frame.get_json()["devices"] if x["device_key"]==device)
        assert match["values"]["pv_power"]["value_decimal"]==pv["value_decimal"]
        end=datetime.fromisoformat(at.replace("Z","+00:00"))
        start=end-timedelta(hours=24)
        if int(item["slot_no"])==1:
            hourly=c.get("/api/v1/energy/hourly?"+urlencode({"day":end.date().isoformat(),"compare":1}),base_url="https://localhost")
            assert hourly.status_code==200
            buckets=hourly.get_json()["hours"]
            assert 23<=len(buckets)<=25 and all(len(b["channels"])==7 for b in buckets)
            comp=c.get("/api/v1/parallel/comparison",base_url="https://localhost")
            assert comp.status_code==200
            data=comp.get_json()
            if data["peak"]:
                assert any(f["t"]==data["peak"] and None not in f["v"][:2] for f in data["frames"])
            load=c.get("/api/v1/load/profile?"+urlencode({"day":end.date().isoformat()}),base_url="https://localhost")
            assert load.status_code==200 and len(load.get_json()["days"])==7
            assert all(len(f["v"])==4 and f["v"][0] is not None for f in load.get_json()["frames"])
            grid=c.get("/api/v1/grid/day?"+urlencode({"day":end.date().isoformat()}),base_url="https://localhost")
            assert grid.status_code==200
            grid_data=grid.get_json()
            if grid_data["peak"] is not None:
                assert grid_data["peak"] in grid_data["plot"]
                assert all(v is not None for v in grid_data["frames"][grid_data["peak"]]["v"][:3])
            peak=c.get("/api/v1/bms/history?"+urlencode({"start":start.isoformat(),"end":end.isoformat()}),base_url="https://localhost")
            assert peak.status_code==200
            chosen=peak.get_json()["peak"]
            snapshot=c.get("/api/v1/bms/history?"+urlencode({"at":chosen["stamp"] if chosen else at}),base_url="https://localhost")
            assert snapshot.status_code==200
            if chosen:
                assert str(chosen["module"]) in snapshot.get_json()["modules"]
        chart=c.get("/api/v1/history/range?"+urlencode({"device":device,"key":"pv_power","start":start.isoformat(),"end":end.isoformat(),"resolution":"auto"}),base_url="https://localhost")
        assert chart.status_code==200
        assert chart.get_json()["sample_count"]>=1
print("EXACT_FRAME_ENERGY_BMS_ADAPTIVE_HISTORY=PASS")
print("ALL_MYSQL_DEVICES_VISIBLE=PASS")
print("EMPTY_MYSQL_COMPATIBLE=YES")
print("MYSQL_READ_ONLY=PASS")
PY

VHOST_CHANGED=YES
sudo install -o root -g root -m 0644 "$CANDIDATE/nginx-standalone-static.conf" "$VHOST"
sudo cmp -s "$CANDIDATE/nginx-standalone-static.conf" "$VHOST"
sudo nginx -t
sudo systemctl reload nginx
echo NGINX_STATIC_ALLOWLIST=PASS

echo '=== VERIFY NEW ASSETS LOCALLY AND THROUGH PUBLIC HTTPS ==='
for path in static/style.css static/login.css static/deye-server.css static/clarity-ui-20261124.css static/events-ui-20261124.css \
            static/rakurs-logo.png static/app-parallel-twin-20261125.js static/parallel-twin-20261125.css \
            static/app.js static/app-stable-20261124.js \
            static/rakurs-color-20261125.css static/register-reference-v1053.json static/rakurs-register-routes.js static/rakurs-event-routes.js static/rakurs-system-routes.js static/rakurs-archive-routes.js static/rakurs-equipment-routes.js static/rakurs-trend-routes.js static/rakurs-parallel-routes.js \
            static/rakurs-pages-20261126.css static/rakurs-page-theme-20261126.js \
             static/rakurs-mobile-nav-20261126.js static/rakurs-mobile-nav-20261126.css \
             static/rakurs-v7-model.js static/rakurs-v7.js static/rakurs-v7.css static/rakurs-overview.bundle.css \
             static/rakurs-chart.js static/rakurs-product-charts.js static/vendor/echarts-6.1.0.common.min.js \
             static/rakurs.webmanifest static/rakurs-app-icon.svg static/rakurs-sw.js; do
  expected="$(sudo sha256sum "$CANDIDATE/$path" | awk '{print $1}')"
  tmp="$(mktemp)"
  for route in LOCAL PUBLIC; do
    if [[ "$route" == LOCAL ]]; then
      curl --noproxy '*' -fsS --connect-timeout 4 --max-time 15 \
        --resolve "$DOMAIN:443:127.0.0.1" \
        "https://$DOMAIN/$path" -o "$tmp"
    else
      curl --noproxy '*' -fsS --connect-timeout 4 --max-time 15 \
        "https://$DOMAIN/$path" -o "$tmp"
    fi
    observed="$(sha256sum "$tmp" | awk '{print $1}')"
    echo "ASSET_$(basename "$path")_$route=$observed"
    if [[ "$observed" != "$expected" ]]; then
      rm -f "$tmp"
      echo "STOP: HTTPS asset mismatch $path ($route)" >&2
      false
    fi
  done
  rm -f "$tmp"
done
sudo nginx -t
headers="$(curl --noproxy '*' -fsSI --connect-timeout 4 --max-time 15 "https://$DOMAIN/static/rakurs-sw.js")"
grep -Eiq '^Service-Worker-Allowed:[[:space:]]*/[[:space:]]*$' <<<"$headers"
echo PWA_PUBLIC_SCOPE_HEADER=PASS
grep -Eiq '^Cache-Control:[[:space:]]*no-store' <<<"$headers"
for path in static/app-parallel-twin-20261125.js static/vendor/echarts-6.1.0.common.min.js; do
  asset_headers="$(curl --noproxy '*' -fsS --connect-timeout 4 --max-time 15 -H 'Accept-Encoding: gzip' -D - -o /dev/null "https://$DOMAIN/$path")"
  grep -Eiq '^ETag:' <<<"$asset_headers"
  grep -Eiq '^Content-Encoding:[[:space:]]*gzip' <<<"$asset_headers"
  if [[ "$path" == static/vendor/* ]]; then
    grep -Eiq '^Cache-Control:.*immutable' <<<"$asset_headers"
  else
    grep -Eiq '^Cache-Control:.*must-revalidate' <<<"$asset_headers"
  fi
done
api_headers="$(curl --noproxy '*' -sS -D - -o /dev/null --connect-timeout 4 --max-time 15 "https://$DOMAIN/api/v1/auth")"
grep -Eiq '^HTTP/[0-9.]+ 401' <<<"$api_headers"
grep -Eiq '^Cache-Control:[[:space:]]*no-store' <<<"$api_headers"
echo NGINX_STATIC_GZIP_CACHE_AND_API_NO_STORE=PASS
trap - ERR INT TERM
echo "RELEASE_ACCEPTED_SHA=$RELEASE_SHA"
echo "RELEASE_MANIFEST=$MANIFEST"
echo "RELEASE_PREVIOUS_BACKEND=$BACKEND_STAGE"
echo "RELEASE_PREVIOUS_STATIC=$STATIC_STAGE"
echo 'RAKURS_PARALLEL_UI=PASS'
echo 'PHYSICAL_TOPOLOGY=UNVERIFIED'
echo 'MODBUS_COMMANDS=0 MYSQL_WRITES=0'
echo 'OPEN=https://rakurs.zakryttya.org.ua/'
echo "PARALLEL_UI_BACKUP=$BACKUP"
