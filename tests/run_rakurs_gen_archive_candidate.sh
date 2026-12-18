#!/usr/bin/env bash
# Read-only A/B benchmark; no deployment or service changes.
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
SHA=$1
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse FETCH_HEAD)" = "$SHA"
BASE=63e4656a2f9b16f9366437be477c35971bd32005
WORK=$(mktemp -d /tmp/rakurs-parallel-candidate.XXXXXXXX)
trap 'rm -rf -- "$WORK"' EXIT
git show "$BASE:deploy/rakurs/standalone/app.py" > "$WORK/base.py"
git show "$SHA:deploy/rakurs/standalone/app.py" > "$WORK/candidate.py"
git show "$SHA:tests/manual_rakurs_gen_archive_candidate.py" > "$WORK/probe.py"
git show "$BASE:deploy/rakurs/standalone/gen_history.py" > "$WORK/base-gen.py"
git show "$SHA:deploy/rakurs/standalone/gen_history.py" > "$WORK/candidate-gen.py"
chmod 755 "$WORK"
chmod 644 "$WORK/"*.py
sudo -v
sudo cmp "$WORK/base.py" /opt/rakurs/standalone/app.py
sudo cmp "$WORK/base-gen.py" /opt/rakurs/standalone/gen_history.py
echo INSTALLED_BACKEND_BASELINE=PASS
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
    exec runuser -u rakurs -- env "${ARGS[@]}" PYTHONPATH=/opt/rakurs \
        /var/lib/rakurs/.venv/bin/python -u "$1/probe.py" "$1/candidate.py" "$1/candidate-gen.py"
' bash "$WORK"
