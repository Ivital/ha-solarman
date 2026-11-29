#!/usr/bin/env bash
# Isolated real Nginx test, no production host and no live credentials.
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
HERE="$ROOT/deploy/rakurs/standalone"
WORK="$(mktemp -d)"
NAME="rakurs-static-ci-$$"
BACKEND=""
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  if [[ -n "$BACKEND" ]]; then kill "$BACKEND" 2>/dev/null || true; fi
  rm -rf "$WORK"
}
trap cleanup EXIT
mkdir -p "$WORK/static/vendor" "$WORK/tls"
chmod 0755 "$WORK" "$WORK/static" "$WORK/static/vendor"
install -m 0644 "$HERE/static/app-parallel-twin-20261125.js" "$WORK/static/app-parallel-twin-20261125.js"
for alias in app.js app-stable-20261124.js; do
  ln "$WORK/static/app-parallel-twin-20261125.js" "$WORK/static/$alias"
  test "$WORK/static/$alias" -ef "$WORK/static/app-parallel-twin-20261125.js"
done
install -m 0644 "$HERE/static/rakurs-overview.bundle.css" "$WORK/static/rakurs-overview.bundle.css"
install -m 0644 "$HERE/static/vendor/echarts-6.1.0.common.min.js" "$WORK/static/vendor/echarts-6.1.0.common.min.js"
install -m 0644 "$HERE/static/rakurs-sw.js" "$WORK/static/rakurs-sw.js"
openssl req -x509 -nodes -newkey rsa:2048 -days 1 -subj '/CN=rakurs.zakryttya.org.ua' \
  -keyout "$WORK/tls/key.pem" -out "$WORK/tls/cert.pem" >/dev/null 2>&1
sed -e 's/listen 443 ssl;/listen 18443 ssl;/' \
    -e 's|/etc/letsencrypt/live/rakurs.zakryttya.org.ua/fullchain.pem|/fixture-tls/cert.pem|' \
    -e 's|/etc/letsencrypt/live/rakurs.zakryttya.org.ua/privkey.pem|/fixture-tls/key.pem|' \
    -e 's|127.0.0.1:8765|127.0.0.1:18765|' \
    "$HERE/nginx-standalone-static.conf" > "$WORK/site.conf"
python - <<'PY' &
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.send_header("Cache-Control","no-store")
        self.end_headers()
    def do_POST(self): self.do_GET()
HTTPServer(("127.0.0.1",18765),Handler).serve_forever()
PY
BACKEND=$!
docker run --rm -d --name "$NAME" --network host \
  -v "$WORK/site.conf:/etc/nginx/conf.d/default.conf:ro" \
  -v "$WORK/tls:/fixture-tls:ro" \
  -v "$WORK/static:/var/www/rakurs-static:ro" nginx:stable-alpine >/dev/null
url=https://rakurs.zakryttya.org.ua:18443
c() { curl --noproxy '*' -ksS --connect-timeout 3 --max-time 10 --resolve rakurs.zakryttya.org.ua:18443:127.0.0.1 "$@"; }
ready=0
for n in $(seq 1 20); do
  if c -f "$url/static/rakurs-sw.js" -o /dev/null 2>/dev/null; then ready=1; break; fi
  sleep 1
done
if [[ "$ready" != 1 ]]; then docker logs "$NAME" >&2; exit 1; fi
docker exec "$NAME" nginx -t
for file in app-parallel-twin-20261125.js app.js app-stable-20261124.js rakurs-overview.bundle.css vendor/echarts-6.1.0.common.min.js; do
  c -f --compressed -D "$WORK/headers" -o "$WORK/body" "$url/static/$file"
  cmp "$HERE/static/$file" "$WORK/body"
  grep -Eiq '^Content-Encoding:[[:space:]]*gzip' "$WORK/headers"
  grep -Eiq '^ETag:' "$WORK/headers"
  if [[ "$file" == vendor/* ]]; then
    grep -Eiq '^Cache-Control:.*immutable' "$WORK/headers"
  else
    grep -Eiq '^Cache-Control:.*must-revalidate' "$WORK/headers"
  fi
done
c -f -D "$WORK/headers" -o /dev/null "$url/static/app-parallel-twin-20261125.js"
etag="$(awk 'tolower($1)=="etag:" {sub(/\r$/,"",$2);print $2}' "$WORK/headers")"
test -n "$etag"
test "$(c -H "If-None-Match: $etag" -o /dev/null -w '%{http_code}' "$url/static/app-parallel-twin-20261125.js")" = 304
c -f -D "$WORK/headers" -o /dev/null "$url/static/rakurs-sw.js"
grep -Eiq '^Cache-Control:[[:space:]]*no-store' "$WORK/headers"
grep -Eiq '^Service-Worker-Allowed:[[:space:]]*/' "$WORK/headers"
test "$(c -D "$WORK/headers" -o /dev/null -w '%{http_code}' "$url/api/v1/auth")" = 401
grep -Eiq '^Cache-Control:[[:space:]]*no-store' "$WORK/headers"
test "$(c -X POST -o /dev/null -w '%{http_code}' "$url/static/app-parallel-twin-20261125.js")" = 403
test "$(c -o /dev/null -w '%{http_code}' "$url/static/does-not-exist.py")" = 404
head -c 65537 /dev/zero > "$WORK/large"
test "$(c -X POST --data-binary @"$WORK/large" -o /dev/null -w '%{http_code}' "$url/login")" = 413
echo RAKURS_REAL_NGINX_STATIC_GZIP_ETAG_PWA_AND_BODY_LIMIT=PASS
