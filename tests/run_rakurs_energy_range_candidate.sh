#!/usr/bin/env bash
# Candidate function execution only: no deployment, schema changes or archive writes.
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
SHA=${1:?Expected candidate SHA}
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse FETCH_HEAD)" = "$SHA"
BASE=34f9f643b5a7be4d7f9c293200b2cbd630c8a88a
WORK=$(mktemp -d /tmp/rakurs-energy-candidate.XXXXXXXX)
trap 'rm -rf -- "$WORK"' EXIT
git show "$BASE:deploy/rakurs/standalone/app.py" > "$WORK/base.py"
git show "$SHA:deploy/rakurs/standalone/app.py" > "$WORK/candidate.py"
git show "$SHA:tests/manual_rakurs_energy_range_candidate.py" > "$WORK/probe.py"
chmod 755 "$WORK"
chmod 644 "$WORK/"*.py
sudo -v
sudo cmp "$WORK/base.py" /opt/rakurs/standalone/app.py
echo INSTALLED_BACKEND_BASELINE=PASS
echo "LOCAL_HEAD=$(git rev-parse HEAD)"
echo "CANDIDATE_SHA=$SHA"
sudo bash -c '
    set -Eeuo pipefail
    PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
    [[ "$PID" =~ ^[1-9][0-9]*$ ]]
    ARGS=()
    while IFS= read -r -d "" E; do
        case "$E" in
            RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_REQUIRE_TLS=*|RAKURS_MYSQL_CA_FILE=*)
                ARGS+=("$E") ;;
        esac
    done < "/proc/$PID/environ"
    exec runuser -u rakurs -- env "${ARGS[@]}" PYTHONPATH=/opt/rakurs         /var/lib/rakurs/.venv/bin/python -u "$1/probe.py" "$1/candidate.py"
' bash "$WORK"
