#!/usr/bin/env bash
# Disposable MySQL only, random password and loopback ephemeral port.
set -Eeuo pipefail
umask 077
cd "$(dirname "$0")/.."
export MYSQL_ROOT_PASSWORD=$(python -c 'import secrets; print(secrets.token_hex(24))')
export MYSQL_ROOT_HOST=%
NAME="rakurs-queue-test-$(python -c 'import secrets; print(secrets.token_hex(8))')"
trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true; unset MYSQL_ROOT_PASSWORD RAKURS_TEST_MYSQL_PASSWORD' EXIT
IMAGE=$(bash tests/resolve_rakurs_ci_mysql_image.sh)
docker run --pull=never --rm -d --name "$NAME" -e MYSQL_ROOT_PASSWORD -e MYSQL_ROOT_HOST \
    -p 127.0.0.1::3306 "$IMAGE" >/dev/null
mysql_exec(){
    docker exec -i -e MYSQL_PWD="$MYSQL_ROOT_PASSWORD" "$NAME" \
        mysql --protocol=TCP -h127.0.0.1 -uroot --batch "$@"
}
for _ in {1..120}; do
    if mysql_exec -e 'SELECT 1' >/dev/null 2>&1; then break; fi
    sleep 1
done
[[ "$(mysql_exec -N -e 'SELECT VERSION()')" == 8.0.45* ]]
mysql_exec -e 'CREATE DATABASE rakurs DEFAULT CHARACTER SET utf8mb4'
mysql_exec < deploy/rakurs/standalone/import_schema.sql >/dev/null
mysql_exec < deploy/rakurs/standalone/import_jobs_schema.sql
# Reapplication must not fail or change existing objects.
mysql_exec < deploy/rakurs/standalone/import_jobs_schema.sql
export RAKURS_TEST_MYSQL_PORT=$(docker port "$NAME" 3306/tcp | awk -F: 'NR==1 {print $NF}')
export RAKURS_TEST_MYSQL_PASSWORD=$MYSQL_ROOT_PASSWORD
[[ "$RAKURS_TEST_MYSQL_PORT" =~ ^[0-9]+$ ]]
python tests/integration_rakurs_import_queue_mysql.py

# Add API procedures and event triggers only after the baseline queue tests.
mysql_exec < deploy/rakurs/standalone/import_job_api_schema.sql >/dev/null
python tests/integration_rakurs_import_job_api_mysql.py

python tests/integration_rakurs_import_worker_grants_mysql.py
