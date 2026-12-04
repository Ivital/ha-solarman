#!/usr/bin/env bash
# Read-only assessment of deployed RAKURS and pinned GitHub sources.
set -Eeuo pipefail
umask 077
ROOT=/home/ivital/deye-monitoring-src
TARGET=/opt/rakurs/standalone
PREFIX=deploy/rakurs/standalone
BASE="${RAKURS_AUDIT_REF:-$(git -C /home/ivital/deye-monitoring-src rev-parse origin/feature/deye-trb145-monitoring)}"
BRANCH=feature/deye-trb145-monitoring
DOMAIN=rakurs.zakryttya.org.ua
VENV=/home/ivital/.venvs/rakurs-tests
cd "$ROOT"
sudo -v
git cat-file -e "$BASE^{commit}"
BEFORE="$(git status --porcelain=v1)"
WORK="$(mktemp -d /tmp/rakurs-site-audit-XXXXXXXX)"
trap 'rm -rf "$WORK"' EXIT

echo '=== A. ACTIVE RELEASE MANIFEST: SHA-256 ==='
MATCH=0; DIFFERENT=0; MISSING=0
STATIC_MATCH=0; STATIC_DIFFERENT=0
git show "$BASE:$PREFIX/parallel_release_manifest.txt" > "$WORK/managed-files"
test -s "$WORK/managed-files"
while IFS= read -r relative; do
  [[ -z "$relative" || "$relative" == \#* ]] && continue
  case "$relative" in
    /*|*'..'*|*'\\'*) echo "INVALID_MANIFEST_PATH=$relative"; exit 2 ;;
  esac
  expected="$(git show "$BASE:$PREFIX/$relative" | sha256sum | cut -d' ' -f1)"
  if ! sudo test -f "$TARGET/$relative"; then
    echo "MISSING=$relative"; MISSING=$((MISSING + 1))
    continue
  fi
  actual="$(sudo sha256sum "$TARGET/$relative" | cut -d' ' -f1)"
  if [[ "$actual" == "$expected" ]]; then
    MATCH=$((MATCH + 1))
  else
    echo "DIFFERENT=$relative"; DIFFERENT=$((DIFFERENT + 1))
  fi
  if [[ "$relative" == static/* ]]; then
    if sudo test -f "/var/www/rakurs-static/${relative#static/}" &&
       [[ "$(sudo sha256sum "/var/www/rakurs-static/${relative#static/}" | cut -d' ' -f1)" == "$expected" ]]; then
      STATIC_MATCH=$((STATIC_MATCH+1))
    else
      echo "STATIC_MIRROR_DIFFERENT=$relative"; STATIC_DIFFERENT=$((STATIC_DIFFERENT+1))
    fi
  fi
done < "$WORK/managed-files"
echo "MANIFEST_MATCH=$MATCH DIFFERENT=$DIFFERENT MISSING=$MISSING"
echo "STATIC_MIRROR_MATCH=$STATIC_MATCH DIFFERENT=$STATIC_DIFFERENT"
(( MATCH>0 && STATIC_MATCH>0 && DIFFERENT==0 && MISSING==0 && STATIC_DIFFERENT==0 )) || { echo "RELEASE_MANIFEST_MISMATCH=FAIL"; exit 1; }

echo '=== B. INSTALLED PYTHON/JS SYNTAX ==='
sudo python3 - <<'PY'
import ast
from pathlib import Path
root=Path('/opt/rakurs/standalone')
files=sorted(root.glob('*.py'))
for p in files:
    ast.parse(p.read_text(encoding='utf-8'), filename=str(p))
print('INSTALLED_PYTHON_SYNTAX=PASS FILES=',len(files))
PY
sudo node --check "$TARGET/static/app-parallel-twin-20261125.js"
echo 'ACTIVE_JS_SYNTAX=PASS'

echo '=== C. NGINX AND SYSTEMD ==='
systemctl is-active rakurs-standalone.service nginx.service
systemctl show rakurs-standalone.service -p ActiveState -p MainPID -p User -p WorkingDirectory -p FragmentPath
sudo nginx -t
for timer in rakurs-alert-monitor.timer rakurs-nasa-daily.timer rakurs-nasa-weekly.timer rakurs-cams-daily.timer; do
  systemctl show "$timer" -p Id -p ActiveState -p LastTriggerUSec -p NextElapseUSecRealtime
  systemctl is-active --quiet "$timer" || { echo "TIMER_INACTIVE=$timer"; exit 1; }
done
for url in /login /api/v1/status /api/v1/parallel; do
  status="$(curl --noproxy '*' -sS -o /dev/null -w '%{http_code}' --connect-timeout 3 --max-time 10 "http://127.0.0.1:8765$url" || true)"
  echo "ANONYMOUS_HTTP $url $status"
done

echo '=== D. PUBLIC HTTPS ACTIVE ASSET CONTENT ==='
for relative in static/rakurs-overview.bundle.css static/rakurs-product-charts.js static/rakurs-equipment-routes.js static/rakurs-parallel-routes.js static/rakurs-v7.js static/app-parallel-twin-20261125.js; do
  expected="$(git show "$BASE:$PREFIX/$relative" | sha256sum | cut -d' ' -f1)"
  if curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 "https://$DOMAIN/$relative" -D "$WORK/asset.headers" -o "$WORK/asset"; then
    actual="$(sha256sum "$WORK/asset" | cut -d' ' -f1)"
    [[ "$actual" == "$expected" ]] || { echo "PUBLIC_ASSET_DIFFERENT=$relative"; exit 1; }
    echo "PUBLIC_ASSET_MATCH=$relative"
    grep -Eiq '^cache-control:.*max-age=0.*must-revalidate' "$WORK/asset.headers" || { echo "V73_MUTABLE_CACHE_POLICY_FAIL=$relative"; exit 1; }
    etag="$(awk 'tolower($1)=="etag:" {sub(/\r$/,""); sub(/^[^:]*:[[:space:]]*/,""); print; exit}' "$WORK/asset.headers")"
    test -n "$etag" || { echo "V73_ETAG_MISSING=$relative"; exit 1; }
    conditional="$(curl --noproxy '*' -sS --connect-timeout 5 --max-time 15 -H "If-None-Match: $etag" -o /dev/null -w '%{http_code}' "https://$DOMAIN/$relative")"
    [[ "$conditional" == 304 ]] || { echo "V73_CONDITIONAL_CACHE_FAIL=$relative STATUS=$conditional"; exit 1; }
    echo "V73_MUTABLE_ASSET_REVALIDATION=PASS FILE=$relative STATUS=$conditional"
  else
    echo "PUBLIC_ASSET_UNAVAILABLE=$relative"; exit 1
  fi
done

echo '=== E. ACTUAL FLASK API: IN-PROCESS READ-ONLY REQUESTS ==='
sudo -u rakurs env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/opt/rakurs \
  RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
  RAKURS_DB_USER=rakurs_web \
  RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
  RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
  /var/lib/rakurs/.venv/bin/python - <<'PY'
import time
from standalone import app as m
with m.open_db() as db:
    with db.cursor() as c:
        c.execute('SELECT id,session_version FROM rakurs_users WHERE is_active=1 ORDER BY id LIMIT 1')
        account=c.fetchone()
if not account:
    raise SystemExit('STOP: no active account for read-only API audit')
guest=m.app.test_client()
for path,expected in [('/login',200),('/api/v1/status',401),('/api/v1/parallel',401)]:
    response=guest.get(path,base_url='https://localhost')
    print('GUEST_API',path,'HTTP',response.status_code,'EXPECTED',expected)
    assert response.status_code==expected,(path,response.status_code,expected)
    response.close()
client=m.app.test_client()
with client.session_transaction(base_url='https://localhost') as session:
    session['uid']=account['id']
    session['ver']=account['session_version']
    session['at']=int(time.time())
paths=[
 '/', '/deye', '/deye/modbus',
 '/api/v1/auth','/api/v1/catalog',
 '/api/v1/status?demo=1','/api/v1/status?real=1',
 '/api/v1/signals','/api/v1/latest?keys=pv_power,battery_soc',
 '/api/v1/history?key=pv_power&hours=24',
 '/api/v1/events','/api/v1/devices',
 '/api/v1/batches','/api/v1/parallel','/api/v1/parallel/health','/api/v1/battery/profile',
 '/api/v1/modbus-fields'
]
failures=0
for path in paths:
    start=time.monotonic()
    try:
        response=client.get(path,base_url='https://localhost')
        elapsed=round((time.monotonic()-start)*1000)
        print('API_CHECK',path.split('?')[0], 'HTTP',response.status_code,'MS',elapsed)
        if response.status_code!=200: failures+=1
        response.close()
    except Exception as exc:
        failures+=1
        print('API_ERROR',path.split('?')[0],type(exc).__name__)
def read(path):
    r=client.get(path,base_url='https://localhost')
    try:return r.get_json() if r.status_code==200 else {}
    finally:r.close()
# Profile real stored calendar periods, without changing data or contacting weather providers.
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
snapshot=read('/api/v1/parallel/snapshot')
stamps=[v.get("observed_at_utc") for d in snapshot.get("devices",[]) for v in d.get("values",{}).values() if v.get("observed_at_utc")]
if stamps:
    day=max(datetime.fromisoformat(t.replace("Z","+00:00")) for t in stamps).astimezone(ZoneInfo("Europe/Kyiv")).date().isoformat()
    analytics=[
        ('energy/profile','date='+day+'&period=day'),
        ('energy/balance','date='+day+'&period=day'),
        ('battery/analytics','date='+day+'&period=day'),
        ('energy/heatmap','month='+day[:7]+'&metric=pv&format=compact-v1'),
        ('parallel/inverter-analytics','date='+day),
        ('parallel/anomalies','date='+day),
        ('weather/pv-forecast/accuracy','date='+day+'&period=day'),
    ]
    # Fixed selected calendar window, one warm-up, then 15 measurements.
    # Nearest-rank P95 is reported, not used as an absolute SLA gate.
    from statistics import median
    from math import ceil
    print("V73_API_PROFILE_SCOPE","DATE",day,"WARMUP",1,"SAMPLES",15,"SCOPE","in-process-authenticated-serial")
    for endpoint,query in analytics:
        warm=client.get('/api/v1/'+endpoint+'?'+query,base_url='https://localhost')
        try:assert warm.status_code==200,(endpoint,"warmup",warm.status_code)
        finally:warm.close()
        samples=[]
        for _ in range(15):
            start=time.monotonic()
            response=client.get('/api/v1/'+endpoint+'?'+query,base_url='https://localhost')
            samples.append(round((time.monotonic()-start)*1000,2))
            assert response.status_code==200,(endpoint,response.status_code)
            payload=response.get_json()
            if endpoint=="weather/pv-forecast/accuracy" and not samples[:-1]:
                diagnostic=payload.get("history_diagnostics",{})
                print("PV_FORECAST_HISTORY_STATE",payload.get("history_state"),"SNAPSHOTS",diagnostic.get("snapshot_count"),
                      "CAPACITY_SLOTS",diagnostic.get("absolute_capacity_slots"),"SLOTS",diagnostic.get("slots"),
                      "LAST_ISSUED",diagnostic.get("last_issued_at_utc"),"REFRESH_ERROR",diagnostic.get("refresh_error"))
            print('V68_API_PROFILE',endpoint,'HTTP',response.status_code,'MS',samples[-1],
                  'BYTES',len(response.data),'STATE',payload.get('state','available'),
                  'SERVER_TIMING',response.headers.get('Server-Timing','unavailable'))
            response.close()
        print('V68_API_PROFILE_SUMMARY',endpoint,'FIRST_MS',samples[0],'MIN_MS',min(samples),'MAX_MS',max(samples))
        print('V71_API_PROFILE_MEAN',endpoint,'MEAN_MS',round(sum(samples)/len(samples),2))
        print('V73_API_PROFILE',endpoint,'N',len(samples),'MEDIAN_MS',round(median(samples),2),
              'P95_MS',sorted(samples)[ceil(.95*len(samples))-1],'MEAN_MS',round(sum(samples)/len(samples),2))
else:
    print('V68_API_PROFILE=NO_ARCHIVE_TIMESTAMPS')
status=read('/api/v1/status')
devices=read('/api/v1/devices')
sc=status.get('registered_devices')
dc=len(devices.get('devices',[]))
print('MYSQL_DEVICE_CONSISTENCY','STATUS_COUNT',sc,'LIST_COUNT',dc,
      'RESULT','MATCH' if sc==dc else 'MISMATCH')
assert sc==dc and status.get('mode')=='real'
print('FLASK_API_HTTP_FAILURES=',failures)
assert failures==0, failures
print('AUTH_API_USED_LOCAL_EPHEMERAL_SESSION_ONLY=YES')
print('MYSQL_WRITES=0 MODBUS_COMMANDS=0')
PY

echo '=== F. RELEASE CODE: FULL SOURCE TESTS IN SEPARATE CLONE ==='
git fetch --no-tags origin "refs/heads/$BRANCH"
PATCH_SHA="$BASE"
git cat-file -e "$PATCH_SHA^{commit}"
git clone --shared --no-checkout -q "$ROOT" "$WORK/source"
git -C "$WORK/source" checkout -q --detach "$PATCH_SHA"
cd "$WORK/source"
test -x "$VENV/bin/python"
"$VENV/bin/python" -m unittest discover -s tests -p 'test_*.py' -q
node --check deploy/rakurs/standalone/static/app-parallel-twin-20261125.js
node tests/test_rakurs_clarity_ui.js
node tests/test_rakurs_ssr_guard.js
bash deploy/rakurs/standalone/deploy_parallel_ui.sh --check

echo '=== G. ORIGINAL CHECKOUT MUST REMAIN INTACT ==='
cd "$ROOT"
[[ "$(git status --porcelain=v1)" == "$BEFORE" ]] || { echo 'ORIGINAL_WORKTREE_CHANGED=YES'; exit 1; }
echo 'ORIGINAL_WORKTREE_UNCHANGED=YES'
echo "PR_HEAD=$PATCH_SHA"
echo 'SITE_AUDIT_READONLY=COMPLETE'
echo 'DEPLOY=NO MYSQL_WRITES=0 MODBUS_COMMANDS=0'
