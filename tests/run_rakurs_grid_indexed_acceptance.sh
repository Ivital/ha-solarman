#!/usr/bin/env bash
# Read-only internal SQL timings and candidate execution; no deploy.
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
SHA=$1
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse FETCH_HEAD)" = "$SHA"
BASE=63e4656a2f9b16f9366437be477c35971bd32005
P=deploy/rakurs/standalone
WORK=$(mktemp -d /tmp/rakurs-grid-hourly.XXXXXXXX)
trap 'rm -rf -- "$WORK"' EXIT
for F in app.py counter_calendar.py archive_integrity.py; do
    git show "$BASE:$P/$F" > "$WORK/base-$F"
    git show "$SHA:$P/$F" > "$WORK/candidate-$F"
done
git show "$SHA:tests/manual_rakurs_grid_indexed_acceptance.py" > "$WORK/probe.py"
chmod 755 "$WORK"
chmod 644 "$WORK/"*.py
sudo -v
for F in app.py counter_calendar.py archive_integrity.py; do
    sudo cmp "$WORK/base-$F" "/opt/rakurs/standalone/$F"
done
echo INSTALLED_BACKEND_BASELINE=PASS
echo "CANDIDATE_SHA=$SHA"
sudo bash -c '
    set -Eeuo pipefail
    PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
    [[ "$PID" =~ ^[1-9][0-9]*$ ]]
    ARGS=()
    while IFS= read -r -d "" E; do
        case "$E" in
            RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_REQUIRE_TLS=*|RAKURS_MYSQL_CA_FILE=*|RAKURS_HISTORY_CACHE_FILE=*|RAKURS_REPORT_CACHE_FILE=*)
                ARGS+=("$E") ;;
        esac
    done < "/proc/$PID/environ"
    exec runuser -u rakurs -- env "${ARGS[@]}" PYTHONPATH=/opt/rakurs \
        /var/lib/rakurs/.venv/bin/python -u "$1/probe.py" "$1/candidate-archive_integrity.py" "$1/candidate-counter_calendar.py"
' bash "$WORK"
