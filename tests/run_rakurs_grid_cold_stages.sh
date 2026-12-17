#!/usr/bin/env bash
# Read-only installed backend stage audit. Do not deploy from this branch.
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
SHA=$1
BASE=64c450a93e41963c70876fe4b053f7ba92dc3ff6
P=deploy/rakurs/standalone
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse FETCH_HEAD)" = "$SHA"
WORK=$(mktemp -d /tmp/rakurs-grid-cold.XXXXXXXX)
trap 'rm -rf -- "$WORK"' EXIT
chmod 755 "$WORK"
git show "$SHA:tests/manual_rakurs_grid_cold_stages.py" > "$WORK/probe.py"
chmod 644 "$WORK/probe.py"
sudo -v
for F in app.py archive_integrity.py common_load_profile.py; do
    git show "$BASE:$P/$F" | sudo cmp -s - "/opt/rakurs/standalone/$F"
    echo "INSTALLED_MATCH=$F"
done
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
        /var/lib/rakurs/.venv/bin/python -B -u "$1/probe.py"
' bash "$WORK"
