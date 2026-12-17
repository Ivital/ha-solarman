#!/usr/bin/env bash
# Temporary materialization benchmark; no deployed file or service changes.
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
SHA=$1
BASE=f3bff3da8b54c2cc385b266c02a271e140013a14
P=deploy/rakurs/standalone
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse FETCH_HEAD)" = "$SHA"
sudo -v
WORK=$(mktemp -d /tmp/rakurs-grid-materialized.XXXXXXXX)
trap 'sudo -n rm -rf -- "$WORK"' EXIT
chmod 755 "$WORK"
sudo install -d -m 0700 -o rakurs -g rakurs "$WORK/cache"
for F in app.py archive_integrity.py common_load_profile.py; do
    git show "$BASE:$P/$F" | sudo cmp -s - "/opt/rakurs/standalone/$F"
    echo "INSTALLED_MATCH=$F"
done
git show "$SHA:$P/grid_report_materialized.py" > "$WORK/grid_report_materialized.py"
git show "$SHA:tests/manual_rakurs_grid_materialized.py" > "$WORK/probe.py"
chmod 644 "$WORK/"*.py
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
        /var/lib/rakurs/.venv/bin/python -B -u "$1/probe.py" "$1/cache"
' bash "$WORK"
