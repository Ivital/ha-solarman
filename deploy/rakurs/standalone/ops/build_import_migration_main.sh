#!/usr/bin/env bash
# Generate a DBA-reviewed migration file from green main. No SQL connection.
set -Eeuo pipefail
umask 077
REV=${1:?exact main SHA}
RELEASE=${2:?release gate run ID}
INFRA=${3:?infrastructure run ID}
[[ $# == 3 && "$REV" =~ ^[a-f0-9]{40}$ && "$RELEASE" =~ ^[0-9]+$ && "$INFRA" =~ ^[0-9]+$ ]]
git fetch origin main
[[ "$(git rev-parse origin/main)" == "$REV" ]]
for spec in "$RELEASE:RAKURS release gate" "$INFRA:RAKURS infrastructure and protocol"; do
    run=${spec%%:*}; name=${spec#*:}
    result=$(gh run view "$run" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
    [[ "$result" == "$name|$REV|main|push|completed|success" ]]
done
P=deploy/rakurs/standalone
for f in import_jobs_schema.sql import_job_api_schema.sql import_worker_grants.sql import_job_api_grants.sql; do
    git cat-file -e "$REV:$P/$f"
done
OUT=$(mktemp "$HOME/RAKURS-IMPORT-MIGRATION-${REV:0:12}.XXXXXXXX.sql")
trap 'rm -f -- "$OUT"' EXIT
{
cat <<'SQL'
-- Execute ONLY after verified backup, with worker/API not yet activated.
-- MySQL CLI batch mode, without --force. DDL auto-commits.
-- Random passwords appear in LOCAL results. Do not share or log them.
USE rakurs;
CREATE TEMPORARY TABLE rakurs_import_migration_guard (
  ok TINYINT NOT NULL CHECK (ok=1)
);
INSERT INTO rakurs_import_migration_guard
SELECT IF(
  VERSION() LIKE '8.0.45%' AND
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA='rakurs' AND ENGINE='InnoDB'
   AND TABLE_NAME IN ('rakurs_import_batches','rakurs_import_values'))=2 AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA='rakurs' AND TABLE_NAME='rakurs_import_batches'
   AND COLUMN_NAME='sha256' AND DATA_TYPE='char'
   AND CHARACTER_MAXIMUM_LENGTH=64 AND COLLATION_NAME='ascii_general_ci')=1 AND
  (SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA='rakurs'
    AND TABLE_NAME IN ('rakurs_import_jobs','rakurs_import_job_steps','rakurs_import_job_events'))=0 AND
  (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA='rakurs'
    AND ROUTINE_NAME IN ('rakurs_import_job_mutate','rakurs_import_job_read'))=0 AND
  (SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA='rakurs'
    AND TRIGGER_NAME IN ('rakurs_import_job_insert_event','rakurs_import_job_update_event',
    'rakurs_import_step_insert_event','rakurs_import_step_update_event'))=0 AND
  (SELECT COUNT(*) FROM mysql.user WHERE
    (User IN ('rakurs_import_worker','rakurs_import_dispatch','rakurs_import_api'))
    OR (User='rakurs_import_api_definer' AND Host='localhost'))=0,1,0);
DROP TEMPORARY TABLE rakurs_import_migration_guard;
SELECT 'IMPORT_MIGRATION_BASELINE=PASS' AS stage;
SQL
git show "$REV:$P/import_jobs_schema.sql"
git show "$REV:$P/import_job_api_schema.sql"
cat <<'SQL'
CREATE USER 'rakurs_import_worker'@'192.168.5.31' IDENTIFIED BY RANDOM PASSWORD REQUIRE SSL;
CREATE USER 'rakurs_import_dispatch'@'192.168.5.31' IDENTIFIED BY RANDOM PASSWORD REQUIRE SSL;
CREATE USER 'rakurs_import_api'@'192.168.5.31' IDENTIFIED BY RANDOM PASSWORD REQUIRE SSL;
SQL
git show "$REV:$P/import_worker_grants.sql"
git show "$REV:$P/import_job_api_grants.sql"
cat <<'SQL'
SELECT TABLE_NAME,ENGINE FROM information_schema.TABLES
 WHERE TABLE_SCHEMA='rakurs' AND TABLE_NAME IN
 ('rakurs_import_jobs','rakurs_import_job_steps','rakurs_import_job_events')
 ORDER BY TABLE_NAME;
SELECT User,Host,ssl_type,account_locked FROM mysql.user
 WHERE User IN ('rakurs_import_worker','rakurs_import_dispatch',
                'rakurs_import_api','rakurs_import_api_definer')
 ORDER BY User,Host;
SELECT 'IMPORT_MIGRATION_DDL_FINISHED=YES' AS stage;
SQL
} > "$OUT"
trap - EXIT
echo "MIGRATION_SQL=$OUT"
sha256sum "$OUT"
echo SQL_EXECUTED=NO
