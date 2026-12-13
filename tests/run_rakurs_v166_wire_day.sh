#!/usr/bin/env bash
# Operator-side CSV and summary only. Do not merge, install or restart anything.
set -Eeuo pipefail
umask 077
sha=${1:?Expected main SHA}
base=05aa359175f83e0a7ad75b1e367e10fcf471a522
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse origin/main)" = "$sha"
test "$(git rev-parse HEAD)" = "$base"
git merge-base --is-ancestor "$base" "$sha"
prefix=deploy/rakurs/standalone
git diff --quiet "$base" "$sha" -- "$prefix"
out=$(mktemp -d "$HOME/RAKURS-V166-WIRE-$(date +%Y%m%d-%H%M%S)-XXXXXXXX")
work=$(mktemp -d /tmp/rakurs-wire.XXXXXXXX)
finish() {
    local rc=$?
    rm -rf -- "$work"
    echo "REPORT_DIR=$out"
    echo "EXIT_STATUS=$rc"
}
trap finish EXIT
git archive "$sha" "$prefix" tests/manual_rakurs_v166_wire_day.py | tar -x -C "$work"
chmod -R a+rX "$work"
sudo -v
{
    echo "AUDIT=$sha BASE=$base"
    sudo -u rakurs env RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
        RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
        RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret PYTHONPATH="$work/deploy/rakurs" \
        timeout -k 3s 75s /var/lib/rakurs/.venv/bin/python -P -B -u \
        "$work/tests/manual_rakurs_v166_wire_day.py" >"$out/frames.partial.csv"
} 2>&1 | tee "$out/summary.log"
mv "$out/frames.partial.csv" "$out/frames.csv"
(cd "$out" && sha256sum frames.csv summary.log | tee SHA256SUMS)
echo RAKURS_V166_WIRE_DAY=PASS
