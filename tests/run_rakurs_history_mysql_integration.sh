#!/usr/bin/env bash
# Fully isolated MySQL8 integration test of the guarded history import.
# No production addresses, credentials, user data or networking to the plant.
set -Eeuo pipefail
umask 077

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DBNAME="rakurs"
PASS="rakurs-only-ci-archive-20261125"
NAME="rakurs-history-ci-$$"
trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true' EXIT

IMAGE=$(bash "$ROOT/tests/resolve_rakurs_ci_mysql_image.sh")
docker run --pull=never -d --name "$NAME" --network none \
  -e MYSQL_ROOT_PASSWORD="$PASS" -e MYSQL_DATABASE="$DBNAME" \
  "$IMAGE" >/dev/null
# No docker network means no MySQL port even on the runner.
ready=0
for attempt in $(seq 1 90); do
  # The image starts a temporary socket-only server for initialization.
  # Require authenticated TCP on the final server, inside network-none
  # loopback only, then verify the socket used by the rest of this test.
  if docker exec "$NAME" mysql --protocol=TCP -h127.0.0.1 --connect-timeout=2 \
      -uroot "-p$PASS" "$DBNAME" --execute='SELECT 1' >/dev/null 2>&1 &&
     docker exec "$NAME" mysql -uroot "-p$PASS" "$DBNAME" \
      --execute='SELECT 1' >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [[ "$ready" != 1 ]]; then
  echo 'INTEGRATION_MYSQL_FINAL_SERVER_READY=FAIL' >&2
  exit 2
fi
echo 'INTEGRATION_MYSQL_FINAL_SERVER_READY=PASS'
query() { docker exec -i "$NAME" mysql -uroot "-p$PASS" "$DBNAME" "$@"; }
[[ "$(query -N -B -e 'SELECT VERSION()')" == 8.0.45* ]]

query < "$ROOT/deploy/rakurs/archive_mysql_schema.sql"
query < "$ROOT/deploy/rakurs/standalone/auth_schema.sql"
query < "$ROOT/deploy/rakurs/standalone/parallel_raw_modbus_schema.sql"
query < "$ROOT/deploy/rakurs/standalone/modbus_full_schema.sql"
query < "$ROOT/deploy/rakurs/standalone/polling_config_schema.sql"

query <<'SQL'
INSERT INTO rakurs_devices
(id,device_key,kind,model,created_at_utc)
VALUES (2,'sim_deye20k_parallel_1','simulation','SUN-20K-SG05LP3-EU-SM2',UTC_TIMESTAMP(6)),
       (3,'sim_deye20k_parallel_2','simulation','SUN-20K-SG05LP3-EU-SM2',UTC_TIMESTAMP(6));
INSERT INTO rakurs_parallel_groups
(id,group_key,model,expected_inverters,battery_mode,topology_status,created_at_utc)
VALUES (1,'deye_sun20k_parallel_shared_battery',
'SUN-20K-SG05LP3-EU-SM2',2,'shared','unverified',UTC_TIMESTAMP(6));
INSERT INTO rakurs_parallel_members
(group_id,device_id,slot_no,member_kind,parallel_role,
transport_verified,member_verified)
VALUES (1,2,1,'simulation','unverified',0,0),
       (1,3,2,'simulation','unverified',0,0);
INSERT INTO rakurs_device_settings
(device_id,display_name,enabled,updated_at_utc)
VALUES (2,'Deye №1',0,UTC_TIMESTAMP(6)),
       (3,'Deye №2',0,UTC_TIMESTAMP(6));

INSERT INTO rakurs_signals
(signal_key,label_uk,unit,verified,verification_note)
VALUES ('pv_power','Сумарна потужність PV','кВт',0,'Synthetic sample');
INSERT INTO rakurs_signals
(signal_key,label_uk,unit,verified,verification_note)
WITH RECURSIVE seq(n) AS (
  SELECT 2 UNION ALL SELECT n+1 FROM seq WHERE n<316
)
SELECT CONCAT('signal_',n), CONCAT('Параметр ',n),'кВт',0,'Synthetic sample'
FROM seq;

INSERT INTO rakurs_modbus_fields
(field_key,profile_name,group_name,field_name,platform,unit,
registers_json,register_sets_json,created_at_utc)
WITH RECURSIVE seq(n) AS (
  SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<624
)
SELECT CONCAT('field_',n),'Deye P3','Info',
       CONCAT('Field ',n),'sensor','W','[]','[]',UTC_TIMESTAMP(6)
FROM seq;

INSERT INTO rakurs_samples
(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,
quality,ingest_source)
SELECT d.id,s.id,'2026-11-25 00:16:18.000000',
'2026-11-25 00:16:18.000000',
IF(s.signal_key='pv_power',5.1,2.3),
'simulated','rakurs_parallel_sim_seed_v1'
FROM rakurs_devices AS d CROSS JOIN rakurs_signals AS s;
INSERT INTO rakurs_modbus_field_samples
(device_id,field_id,observed_at_utc,received_at_utc,value_decimal,
value_text,quality,ingest_source)
SELECT d.id,f.id,'2026-11-25 00:16:18.000000',
'2026-11-25 00:16:18.000000',1.5,
IF(f.field_key='field_1','SIM-PROFILE-01-UNIT1',NULL),
'simulated','rakurs_parallel_sim_seed_v1'
FROM rakurs_devices AS d CROSS JOIN rakurs_modbus_fields AS f;

INSERT INTO rakurs_modbus_poll_runs
(device_id,poll_uid,observed_at_utc,finished_at_utc,transport,slave_id,
status,quality,ingest_source,request_count,response_count,created_at_utc)
VALUES (2,'simdeye20k_parallel_1_v1','2026-11-25 00:16:18',
'2026-11-25 00:16:18','simulation',NULL,'simulated','simulated',
'rakurs_parallel_sim_seed_v1',1,1,UTC_TIMESTAMP(6)),
(3,'simdeye20k_parallel_2_v1','2026-11-25 00:16:18',
'2026-11-25 00:16:18','simulation',NULL,'simulated','simulated',
'rakurs_parallel_sim_seed_v1',1,1,UTC_TIMESTAMP(6));
INSERT INTO rakurs_ingest_batches
(device_id,started_at_utc,finished_at_utc,received_count,accepted_count,status)
VALUES (2,UTC_TIMESTAMP(6),UTC_TIMESTAMP(6),940,940,'simulated'),
(3,UTC_TIMESTAMP(6),UTC_TIMESTAMP(6),940,940,'simulated');
SQL

docker cp "$ROOT/deploy/rakurs/standalone/populate_two_deye_history.sql" \
  "$NAME:/tmp/populate_two_deye_history.sql"

docker exec "$NAME" mysql -uroot "-p$PASS" "$DBNAME" \
  --execute='source /tmp/populate_two_deye_history.sql'

actual="$(docker exec "$NAME" mysql -uroot "-p$PASS" "$DBNAME" -N -B \
  --execute="SELECT CONCAT(
  (SELECT COUNT(*) FROM rakurs_devices),':',
  (SELECT COUNT(*) FROM rakurs_samples),':',
  (SELECT COUNT(*) FROM rakurs_modbus_field_samples),':',
  (SELECT COUNT(*) FROM rakurs_parallel_members WHERE member_kind='archive'),':',
  (SELECT COUNT(*) FROM rakurs_samples WHERE quality='generated'),':',
  (SELECT COUNT(*) FROM rakurs_poll_settings WHERE enabled=1),':',
  (SELECT COUNT(*) FROM rakurs_modbus_field_samples WHERE value_text LIKE 'SIM-PROFILE%'),':',
  (SELECT IF(ABS(
    (SELECT m.value_decimal FROM rakurs_samples AS m JOIN rakurs_signals AS sig
      ON sig.id=m.signal_id WHERE m.device_id=2 AND sig.signal_key='pv_power'
      ORDER BY m.observed_at_utc DESC LIMIT 1)-
    (SELECT m.value_decimal FROM rakurs_samples AS m JOIN rakurs_signals AS sig
      ON sig.id=m.signal_id WHERE m.device_id=3 AND sig.signal_key='pv_power'
      ORDER BY m.observed_at_utc DESC LIMIT 1))>0.1,1,0)))")"
test "$actual" = '2:212984:210912:2:212984:0:0:1' || {
  echo "INTEGRATION_MYSQL_POSTVERIFY_FAIL=$actual" >&2
  exit 2
}
# Refuse a repeat, never accidentally double-insert history.
if docker exec "$NAME" mysql -uroot "-p$PASS" "$DBNAME" \
    --execute='source /tmp/populate_two_deye_history.sql' >/dev/null 2>&1; then
  echo 'INTEGRATION_IDEMPOTENCE_GUARD=FAIL: repeated source unexpectedly succeeded' >&2
  exit 2
fi
echo 'INTEGRATION_MYSQL_POSTVERIFY=PASS'
echo 'INTEGRATION_IDEMPOTENCE_GUARD=PASS'
echo 'HARDWARE_MODBUS_COMMANDS=0'

# Validate the exact production grant generator in the isolated MySQL8
# instance; only the account host is changed to 127.0.0.1 for CI.
query <<'SQL'
CREATE USER 'rakurs_ingest'@'127.0.0.1' IDENTIFIED BY 'ci-ingest-only-password' REQUIRE SSL;
SQL
PYTHONPATH="$ROOT/deploy/rakurs/standalone" python3 - <<'PY' | query
from provision_mysql_ingest import grants
print(";\n".join(grants("127.0.0.1"))+";")
PY
ingest() {
  docker exec -i "$NAME" mysql --protocol=TCP -h127.0.0.1 --ssl-mode=REQUIRED \
    -urakurs_ingest -pci-ingest-only-password "$DBNAME" "$@"
}
ingest <<'SQL'
START TRANSACTION;
SELECT id,kind FROM rakurs_devices ORDER BY id LIMIT 1 FOR SHARE;
SELECT modbus_address FROM rakurs_parallel_members LIMIT 1 FOR SHARE;
SELECT payload_sha256 FROM rakurs_modbus_poll_fingerprints LIMIT 1 FOR SHARE;
UPDATE rakurs_poll_runtime SET worker_heartbeat_utc=UTC_TIMESTAMP(6) WHERE id=1;
INSERT INTO rakurs_modbus_poll_runs
(device_id,poll_uid,observed_at_utc,transport,slave_id,status,quality,ingest_source,created_at_utc)
VALUES (2,'ci_ingest_permission_fixture',UTC_TIMESTAMP(6),'gateway',1,'complete','good','ci_fixture',UTC_TIMESTAMP(6));
SET @poll=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_frames
(poll_id,device_id,sequence_no,captured_at_utc,function_code,start_address,requested_count,status)
VALUES (@poll,2,1,UTC_TIMESTAMP(6),3,0,1,'ok');
SET @frame=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_register_samples
(poll_id,frame_id,device_id,observed_at_utc,function_code,register_address,raw_uint16,quality,ingest_source)
VALUES (@poll,@frame,2,UTC_TIMESTAMP(6),3,0,5,'good','ci_fixture');
INSERT INTO rakurs_modbus_poll_fingerprints(poll_id,payload_sha256,created_at_utc)
VALUES (@poll,REPEAT('a',64),UTC_TIMESTAMP(6));
INSERT INTO rakurs_device_events(device_id,observed_at_utc,severity,event_code,message,source)
VALUES (2,UTC_TIMESTAMP(6),'warning','CI_GRANT_TEST','Rollback-only privilege fixture','ci_fixture');
ROLLBACK;
SQL
# The actual collector must not have rights to change metadata, polling
# switches, fingerprints, auth or historical measurements.
for statement in \
  'UPDATE rakurs_devices SET kind=kind WHERE 1=0' \
  'UPDATE rakurs_poll_settings SET enabled=enabled WHERE 1=0' \
  'UPDATE rakurs_modbus_poll_fingerprints SET payload_sha256=payload_sha256 WHERE 1=0' \
  'DELETE FROM rakurs_modbus_poll_runs WHERE 1=0' \
  'SELECT id FROM rakurs_users LIMIT 0' \
  'INSERT INTO rakurs_samples SELECT * FROM rakurs_samples WHERE 1=0' \
  'INSERT INTO rakurs_modbus_field_samples SELECT * FROM rakurs_modbus_field_samples WHERE 1=0'
do
    if ingest --execute="$statement" >/dev/null 2>&1; then
        echo "INGEST_PRIVILEGE_DENIAL=FAIL" >&2
        exit 2
    fi
done
if docker exec "$NAME" mysql --protocol=TCP -h127.0.0.1 --ssl-mode=DISABLED \
   -urakurs_ingest -pci-ingest-only-password "$DBNAME" --execute='SELECT 1' >/dev/null 2>&1; then
    echo "INGEST_TLS_REQUIRED=FAIL" >&2
    exit 2
fi
echo 'INGEST_SHARED_LOCKS_AND_PRIVILEGE_DENIAL=PASS'
echo 'INGEST_TLS_REQUIRED=PASS'

# Validate the new command mailbox using actual MySQL 8 permissions. All
# users and fixtures remain inside this network-none Docker instance.
query <<'SQL'
CREATE USER IF NOT EXISTS 'rakurs_web'@'127.0.0.1' IDENTIFIED BY 'ci-web-only-password' REQUIRE SSL;
SQL
sed "s/@'192.168.5.31'/@'127.0.0.1'/g" \
  "$ROOT/deploy/rakurs/standalone/manual_poll_schema.sql" | query
web() {
  docker exec -i "$NAME" mysql --protocol=TCP -h127.0.0.1 --ssl-mode=REQUIRED \
    -urakurs_web -pci-web-only-password "$DBNAME" "$@"
}
web <<'SQL'
UPDATE rakurs_poll_manual SET request_id=REPEAT('a',32),device_id=2,state='queued',
requested_at_utc=UTC_TIMESTAMP(6) WHERE id=1;
SQL
ingest <<'SQL'
UPDATE rakurs_poll_manual SET worker_seen_utc=UTC_TIMESTAMP(6),state='running',
started_at_utc=UTC_TIMESTAMP(6) WHERE id=1;
UPDATE rakurs_poll_manual SET state='complete',finished_at_utc=UTC_TIMESTAMP(6) WHERE id=1;
SQL
test "$(web -N -B --execute='SELECT state FROM rakurs_poll_manual WHERE id=1')" = complete
if ingest --execute="UPDATE rakurs_poll_manual SET device_id=3 WHERE id=1" >/dev/null 2>&1 ||
   web --execute="UPDATE rakurs_poll_manual SET worker_seen_utc=UTC_TIMESTAMP(6) WHERE id=1" >/dev/null 2>&1; then
  echo 'MANUAL_POLL_PRIVILEGE_DENIAL=FAIL' >&2
  exit 2
fi
echo 'MANUAL_POLL_SCHEMA_AND_PRIVILEGES=PASS'
query < "$ROOT/deploy/rakurs/standalone/verified_decode_schema.sql"
query <<'SQL'
CREATE USER 'rakurs_decoder'@'127.0.0.1' IDENTIFIED BY 'ci-decoder-only-password' REQUIRE SSL;
SQL
sed "s/@'192.168.5.31'/@'127.0.0.1'/g" "$ROOT/deploy/rakurs/standalone/verified_decode_grants.sql" | query
decoder() {
  docker exec -i "$NAME" mysql --protocol=TCP -h127.0.0.1 --ssl-mode=REQUIRED -urakurs_decoder -pci-decoder-only-password "$DBNAME" "$@"
}
decoder <<'SQL'
START TRANSACTION;
SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE;
UPDATE rakurs_decoder_progress SET last_poll_id=0,updated_at_utc=UTC_TIMESTAMP(6) WHERE id=1;
COMMIT;
SELECT COUNT(*) FROM rakurs_decoder_bindings;
SQL
if decoder --execute="UPDATE rakurs_decoder_bindings SET enabled=1 WHERE 1=0" >/dev/null 2>&1 ||
   decoder --execute="DELETE FROM rakurs_modbus_register_samples WHERE 1=0" >/dev/null 2>&1 ||
   decoder --execute="INSERT INTO rakurs_device_events(device_id,observed_at_utc,severity,event_code,message,source) VALUES(2,UTC_TIMESTAMP(6),'info','CI','CI','CI')" >/dev/null 2>&1; then
  echo 'DECODER_PRIVILEGE_DENIAL=FAIL' >&2
  exit 2
fi
echo 'DECODER_SCHEMA_AND_PRIVILEGES=PASS'

# Distinct addresses, times, devices and provenance; use only the
# isolated CI database to exercise the production latest-register query.
query <<'SQL'
INSERT INTO rakurs_modbus_poll_runs
(device_id,poll_uid,observed_at_utc,transport,slave_id,status,quality,ingest_source,created_at_utc)
VALUES (2,'ci_raw_latest_1','2026-12-04 12:00:00','gateway',1,'complete','good','rakurs_poll_worker',UTC_TIMESTAMP(6));
SET @p=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_frames
(poll_id,device_id,sequence_no,captured_at_utc,function_code,start_address,requested_count,status)
VALUES (@p,2,1,'2026-12-04 12:00:00',3,588,1,'ok');
SET @f=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_register_samples
(poll_id,frame_id,device_id,observed_at_utc,function_code,register_address,raw_uint16,quality,ingest_source)
VALUES (@p,@f,2,'2026-12-04 12:00:00',3,588,69,'good','rakurs_poll_worker');
INSERT INTO rakurs_modbus_poll_runs
(device_id,poll_uid,observed_at_utc,transport,slave_id,status,quality,ingest_source,created_at_utc)
VALUES (2,'ci_raw_latest_2','2026-12-04 12:01:00','gateway',1,'complete','good','rakurs_full_scan',UTC_TIMESTAMP(6));
SET @p=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_frames
(poll_id,device_id,sequence_no,captured_at_utc,function_code,start_address,requested_count,status)
VALUES (@p,2,1,'2026-12-04 12:01:00',3,588,1,'ok'),
       (@p,2,2,'2026-12-04 12:01:00',3,102,1,'ok');
INSERT INTO rakurs_modbus_register_samples
(poll_id,frame_id,device_id,observed_at_utc,function_code,register_address,raw_uint16,quality,ingest_source)
SELECT @p,id,2,'2026-12-04 12:01:00',3,start_address,IF(start_address=588,70,600),'good','rakurs_full_scan'
FROM rakurs_modbus_frames WHERE poll_id=@p;
SQL

# Execute the actual application analytics SELECTs against this isolated database.
# Test counters are inserted only after the history import and exact-count checks.
query <<'SQL'
INSERT INTO rakurs_signals(signal_key,label_uk,unit,verified,verification_note)
VALUES ('pv_energy_total','PV counter','кВт·год',0,'CI fixture'),
       ('grid_import_total','Import counter','кВт·год',0,'CI fixture');
INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
SELECT 2,s.id,t.stamp,t.stamp,CASE WHEN s.signal_key='pv_energy_total' THEN t.pv ELSE t.imp END,'good','ci_energy_counter'
FROM rakurs_signals s CROSS JOIN (
  SELECT '2026-11-25 00:00:00' AS stamp,10.5 AS pv,7 AS imp
  UNION ALL SELECT '2026-11-25 00:10:00',11.7,3
  UNION ALL SELECT '2026-11-25 00:16:18',13.7,4
) t WHERE s.signal_key IN ('pv_energy_total','grid_import_total');
SQL
query <<'SQL'
SET SESSION cte_max_recursion_depth=2000;
INSERT INTO rakurs_signals(signal_key,label_uk,unit,verified,verification_note) VALUES ('ci_dense_signal','Dense chart fixture','кВт',0,'CI fixture');
INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
WITH RECURSIVE seq(n) AS (SELECT 0 UNION ALL SELECT n+1 FROM seq WHERE n<1199)
SELECT 2,s.id,TIMESTAMPADD(SECOND,n,'2026-11-24 12:30:00.123456'),
'2026-11-24 13:00:00',CASE WHEN n=600 THEN 10000 WHEN n=601 THEN -9000 ELSE MOD(n,9) END,'generated','ci_chart_resolution'
FROM rakurs_signals s CROSS JOIN seq WHERE s.signal_key='ci_dense_signal';
-- Independent slot 2, distinct extrema, zero and NULL at the same time.
INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
WITH RECURSIVE seq(n) AS (SELECT 0 UNION ALL SELECT n+1 FROM seq WHERE n<1199)
SELECT 3,s.id,TIMESTAMPADD(SECOND,n,'2026-11-24 12:30:00.123456'),
'2026-11-24 13:00:00',CASE WHEN n=600 THEN 20000 WHEN n=601 THEN -18000 WHEN n=0 THEN NULL ELSE MOD(n,9) END,
'good','ci_chart_resolution'
FROM rakurs_signals s CROSS JOIN seq WHERE s.signal_key='ci_dense_signal';
SQL
# V71 exact boundary, null, reset, multi-device and missing-hour fixtures.
# Outside the existing history count and cursor tests' time range.
query <<'SQL'
INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
SELECT d.id,s.id,t.stamp,t.stamp,CASE WHEN t.val IS NULL THEN NULL ELSE t.val+d.id END,
 CASE WHEN s.signal_key='pv_power' OR t.stamp IN ('2026-10-25 04:10:00.000000','2026-10-25 05:00:00.000000') THEN 'generated' ELSE 'good' END,'ci_v71_boundary'
FROM rakurs_devices d CROSS JOIN rakurs_signals s CROSS JOIN (
  SELECT '2026-10-25 00:00:00.000000' AS stamp,10 AS val
  UNION ALL SELECT '2026-10-25 00:59:59.999999',12
  UNION ALL SELECT '2026-10-25 01:00:00.000000',13
  UNION ALL SELECT '2026-10-25 01:00:00.000001',NULL
  UNION ALL SELECT '2026-10-25 01:40:00.000000',2
  UNION ALL SELECT '2026-10-25 01:50:00.000000',1
  UNION ALL SELECT '2026-10-25 02:00:00.000000',4
  UNION ALL SELECT '2026-10-25 04:10:00.000000',1
  UNION ALL SELECT '2026-10-25 05:00:00.000000',3
  UNION ALL SELECT '2026-10-25 06:10:00.000000',1
  UNION ALL SELECT '2026-10-25 06:10:00.000001',2
) t WHERE s.signal_key IN ('pv_energy_total','grid_import_total','pv_power');
-- Reproduce the production cursor mismatch with irregular microseconds.
-- Use a historical window outside existing analytics fixtures.
INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
SELECT 2,s.id,t.stamp,t.stamp,t.val,'good','ci_v89_cursor_regression'
FROM rakurs_signals s CROSS JOIN (
  SELECT '2026-10-20 08:27:33.465465' AS stamp,0.230 AS val
  UNION ALL SELECT '2026-10-20 08:28:40.182555',0.234
  UNION ALL SELECT '2026-10-20 08:28:40.182556',0.235
) t WHERE s.signal_key='pv_power';
-- Prior-day data, including the exact Kyiv midnight shared boundary.
INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
SELECT d.id,s.id,t.stamp,t.stamp,t.val+d.id,'good','ci_v72_causal_range'
FROM rakurs_devices d CROSS JOIN rakurs_signals s CROSS JOIN (
  SELECT '2026-10-24 19:00:00.000000' AS stamp,4 AS val
  UNION ALL SELECT '2026-10-24 20:00:00.000000',5
  UNION ALL SELECT '2026-10-24 20:59:59.999999',6
  UNION ALL SELECT '2026-10-24 21:00:00.000000',7
) t WHERE s.signal_key IN ('pv_energy_total','grid_import_total');
SQL
# V173: a newer unverified sample must never inherit the previous evidence.
query <<'SQL'
INSERT INTO rakurs_modbus_field_samples
(device_id,field_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
VALUES (2,1,'2026-12-04 12:00:00',UTC_TIMESTAMP(6),0,'good','rakurs_verified_decoder'),
       (2,2,'2026-12-04 12:00:00',UTC_TIMESTAMP(6),1,'good','rakurs_verified_decoder'),
       (2,2,'2026-12-04 12:00:00.000001',UTC_TIMESTAMP(6),NULL,'invalid','ci_missing');
INSERT INTO rakurs_decoded_evidence
(device_id,field_id,observed_at_utc,poll_id,frame_id,mapping_revision)
SELECT s.device_id,s.field_id,s.observed_at_utc,p.id,f.id,REPEAT('a',64)
FROM rakurs_modbus_field_samples s
JOIN rakurs_modbus_poll_runs p ON p.device_id=s.device_id AND p.poll_uid='ci_raw_latest_1'
JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.captured_at_utc=s.observed_at_utc
WHERE s.device_id=2 AND s.field_id IN (1,2) AND s.observed_at_utc='2026-12-04 12:00:00';
SQL
# Daily wire export. A true zero with exact provenance, and an unrelated field.
query <<'SQL'
SET @stamp='2026-12-03 00:00:00.000001';
INSERT INTO rakurs_modbus_poll_runs
(device_id,poll_uid,observed_at_utc,transport,slave_id,status,quality,ingest_source,created_at_utc)
VALUES (2,CONCAT('v100p_',REPEAT('b',32),'_02'),@stamp,'gateway',2,'complete','good','rakurs_full_scan',UTC_TIMESTAMP(6));
SET @poll=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_frames
(poll_id,device_id,sequence_no,captured_at_utc,function_code,start_address,requested_count,status)
VALUES (@poll,2,1,@stamp,3,584,125,'ok');
SET @frame=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_field_samples
(device_id,field_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
VALUES (2,1,@stamp,UTC_TIMESTAMP(6),0,'good','rakurs_verified_decoder');
INSERT INTO rakurs_decoded_evidence
(device_id,field_id,observed_at_utc,poll_id,frame_id,mapping_revision)
VALUES (2,1,@stamp,@poll,@frame,REPEAT('b',64));
SQL
RAKURS_CI_CONTAINER="$NAME" RAKURS_CI_PASSWORD="$PASS" PYTHONPATH="$ROOT/deploy/rakurs:$ROOT/tests" python3 - <<'PY'
import os
import subprocess
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch
from standalone import app as module, core_blueprint as core_routes, grid_load_blueprint as grid_load_routes, weather_pv_blueprint as weather_pv_routes, parallel_blueprint as parallel_routes, battery_blueprint as battery_routes

def literal(value):
    if value is None:
        return 'NULL'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, datetime):
        value = value.isoformat(sep=" ")
    assert isinstance(value, str)
    assert chr(92) not in value
    return "'" + value.replace("'", "''") + "'"

def query(sql, params=()):
    assert sql.lstrip().upper().startswith(("SELECT ", "WITH ", "EXPLAIN SELECT ", "EXPLAIN WITH "))
    statement = sql % tuple(literal(p) for p in params)
    cmd = ["docker", "exec", "-i", os.environ["RAKURS_CI_CONTAINER"], "mysql",
           "-uroot", "-p" + os.environ["RAKURS_CI_PASSWORD"], "rakurs", "--batch", "--raw"]
    result = subprocess.run(cmd, input=statement, text=True, capture_output=True)
    if result.returncode:
        raise AssertionError("Isolated MySQL query failed: "+result.stderr)
    lines = result.stdout.splitlines()
    if len(lines) < 2:
        return []
    names = lines[0].split("\t")
    rows = []
    for line in lines[1:]:
        row = dict(zip(names, line.split("\t")))
        for key, value in row.items():
            if value == "NULL":
                row[key] = None
            elif key in {"stamp", "t", "first_at", "last_at", "observed_at_utc", "received_at_utc"}:
                row[key] = datetime.fromisoformat(value)
            elif key in {"samples", "valid_samples", "decreases"}:
                row[key] = int(value)
            elif key in {"opening_value", "closing_value", "value_decimal"}:
                row[key] = Decimal(value)
        rows.append(row)
    return rows

def one(sql, params=()):
    result = query(sql, params)
    return result[0] if result else None

from manual_rakurs_v166_wire_day import frames
lo, hi = datetime(2026,12,3), datetime(2026,12,3,1)
mapping = {"p3_0184":dict(field_id=1, mapping_revision="b"*64, signal_id=None),
           "p3_0220":dict(field_id=2, mapping_revision="b"*64, signal_id=None)}
row, = frames(query, 2, mapping, lo, hi)
assert Decimal(row["db_grid"]) == 0 and row["db_pv"] is None
mapping["p3_0184"]["mapping_revision"] = "a"*64
row, = frames(query, 2, mapping, lo, hi)
assert row["db_grid"] is None
assert not list(frames(query, 2, mapping, lo, lo.replace(microsecond=1)))
print("INTEGRATION_MYSQL_V166_WIRE_EXACT_FRAME=PASS")
from standalone.archive_integrity import poll_details
uid = "v100p_" + "b"*32
evidence, = poll_details(query, [uid])
assert evidence["poll_uid"] == uid+"_02" and evidence["frame_id"] == row["frame_id"]
assert evidence["fingerprint_poll_id"] is None and evidence["frame_status"] == "ok"
assert poll_details(query, ["v100p_"+"e"*32]) == []
print("INTEGRATION_MYSQL_V166_EXACT_POLL_DIAGNOSTICS=PASS")
from standalone.archive_integrity import channel_rows
attempt, = channel_rows(query, 2, lo, hi)
assert attempt["poll_uid"] == uid+"_02" and attempt["frame_id"] == row["frame_id"]
assert attempt["fingerprint_poll_id"] is None and attempt["start_address"] == "584"
assert not list(channel_rows(query, 2, lo, lo.replace(microsecond=1)))
print("INTEGRATION_MYSQL_V166_CHANNEL_DAY=PASS")

from standalone.archive_integrity import day_frames
battery = day_frames(query,2,{"p3_0156":dict(field_id=1, mapping_revision="b"*64, signal_id=None)},lo,hi)
assert battery[uid]["frame_id"] is None and Decimal(battery[uid]["watts"]) == 0 and battery[uid]["amps"] is None
assert not day_frames(query,3,{},lo,hi)
print("INTEGRATION_MYSQL_V166_BATTERY_FRAMES=PASS")

from standalone.archive_integrity import GRID_DAY_FIELDS, grid_records
bindings = {key:dict(field_id=n, mapping_revision="b"*64, signal_id=None)
            for n,(key,*_) in enumerate(GRID_DAY_FIELDS.values(),1)}
phase = day_frames(query,2,bindings,lo,hi,fields=GRID_DAY_FIELDS)
assert phase[uid]["frame_id"] is None and Decimal(phase[uid]["l1"]) == 0
assert grid_records(phase.values())["voltage_counts"] == {"unknown":1}
with patch.object(module, "rows", side_effect=query):
    assert module.current_selected_signal_rows(999999) == []
print("INTEGRATION_MYSQL_V166_PHASE_AND_RULE_SQL=PASS")
from standalone.archive_integrity import extended_day
assert extended_day(query,2,lo,hi)["state"]=="empty"
print("INTEGRATION_MYSQL_V166_EXTENDED_SQL=PASS")

from standalone.ops.audit_v169_coverage import field_latest
def profile_query(sql, params):
    records = query(sql, params)
    for row in records:
        for key, value in row.items():
            if key in ("device_id", "field_id"):
                row[key] = int(value)
            elif key.startswith("stamp_") and value is not None:
                row[key] = datetime.fromisoformat(value)
    return records

with patch.object(module, "rows", side_effect=profile_query):
    profile = field_latest(module, 2, list(range(1, 18)) + [999999])
    assert set(profile) == set(range(1, 18))
    assert profile[1]["value_decimal"] == 0 and profile[1]["evidence_revision"] == "a"*64
    assert profile[1]["frame_status"] == "ok" and profile[1]["poll_status"] == "complete"
    assert profile[2]["observed_at_utc"].microsecond == 1 and profile[2]["quality"] == "invalid"
    assert "evidence_revision" not in profile[2]
    other = field_latest(module, 3, [1, 2, 999999])
    assert set(other) == {1, 2} and all("evidence_revision" not in r for r in other.values())
    assert other[1]["observed_at_utc"] != profile[1]["observed_at_utc"]
    from standalone.ops.replay_v173_outside import stored_rows
    batch = [({"field_id": n}, profile[n]["observed_at_utc"]) for n in (1, 2)]
    exact = {int(r["field_id"]): r for r in stored_rows(module, 2, batch)}
    assert exact[1]["evidence_revision"] == "a"*64 and Decimal(exact[1]["sample_decimal"]) == 0
    assert exact[2]["evidence_frame_id"] is None
    assert stored_rows(module, 3, batch) == []
    print("INTEGRATION_MYSQL_V173_LATEST_EXACT_KEYS=PASS")

with patch.object(module,"rows",side_effect=query):
    raw=module.latest_raw_register_rows(2)
    values={int(r["register_address"]):int(r["raw_uint16"]) for r in raw}
    assert values=={102:600,588:70},values
    assert not module.latest_raw_register_rows(3)
print("INTEGRATION_MYSQL_FULL_RAW_LATEST=PASS")

# Exercise the actual API SQL on isolated MySQL 8.  Adjacent microseconds
# can contain different values: exact and prior agree only at the same cursor.
from datetime import timedelta
from urllib.parse import urlencode
cursor_devices=[dict(id=2,device_key="ci_2",slot_no=1),dict(id=3,device_key="ci_3",slot_no=2)]
def cursor_query(sql,params=()):
    result=query(sql,params)
    for row in result:
        if "device_id" in row:row["device_id"]=int(row["device_id"])
    return result

def archive_frame(mode,at):
    with module.app.test_request_context("/api/v1/parallel/frame?"+urlencode({"mode":mode,"at":module.serialize(at)})):
        result=parallel_routes.parallel_archive_frame().get_json()
    assert result["frame_mode"]==mode and result["aggregate_verified"] is False
    assert len(result["devices"])==2
    for device in result["devices"]:
        did=next(d["id"] for d in cursor_devices if d["device_key"]==device["device_key"])
        for key in module.PARALLEL_SIGNAL_KEYS:
            prior=at if mode=="exact" else at-timedelta(seconds=90)
            oracle=query("SELECT x.value_decimal,x.observed_at_utc,x.quality,s.unit FROM rakurs_samples x "
                         "JOIN rakurs_signals s ON s.id=x.signal_id WHERE x.device_id=%s AND s.signal_key=%s "
                         "AND x.observed_at_utc BETWEEN %s AND %s ORDER BY x.observed_at_utc DESC LIMIT 1",
                         (did,key,prior,at))
            got=device["values"].get(key)
            if not oracle:
                assert got is None,(mode,at,did,key,got)
                continue
            assert got is not None,(mode,at,did,key,oracle)
            expected=oracle[0]
            assert got["observed_at_utc"]==module.serialize(expected["observed_at_utc"]),(mode,at,did,key,got,expected)
            assert got["quality"]==expected["quality"] and got["unit"]==expected["unit"]
            assert (Decimal(got["value_decimal"]) if got["value_decimal"] is not None else None)==expected["value_decimal"],(mode,at,did,key,got,expected)
            if mode=="prior":
                assert got["cursor_lag_us"]==(at-expected["observed_at_utc"])//timedelta(microseconds=1)
    return result

with patch.object(module,"parallel_registered_devices",return_value=cursor_devices),patch.object(module,"rows",side_effect=cursor_query):
    at=datetime(2026,10,25,6,10)
    exact=archive_frame("exact",at)
    prior=archive_frame("prior",at)
    shifted=archive_frame("prior",at+timedelta(microseconds=1))
    for i,did in enumerate((2,3)):
        def pv(result):return Decimal(result["devices"][i]["values"]["pv_power"]["value_decimal"])
        assert pv(exact)==pv(prior)==Decimal(1+did)
        assert pv(shifted)==Decimal(2+did)
    last=at+timedelta(microseconds=1)
    edge=archive_frame("prior",last+timedelta(seconds=90))
    assert all(d["values"]["pv_power"]["cursor_lag_us"]==90000000 for d in edge["devices"])
    beyond=archive_frame("prior",last+timedelta(seconds=90,microseconds=1))
    assert all("pv_power" not in d["values"] for d in beyond["devices"])
    production_at=datetime(2026,10,20,8,28,40,182555)
    fixture=query("SELECT value_decimal,observed_at_utc FROM rakurs_samples WHERE device_id=2 AND ingest_source=%s ORDER BY observed_at_utc",("ci_v89_cursor_regression",))
    assert [r["value_decimal"] for r in fixture]==[Decimal("0.230"),Decimal("0.234"),Decimal("0.235")],("Missing production cursor fixture",fixture)
    print("INTEGRATION_MYSQL_V89_FIXTURE_PRESENT=PASS")
    for mode in ("exact","prior"):
        matched=archive_frame(mode,production_at)
        pv=matched["devices"][0]["values"]["pv_power"]
        assert Decimal(pv["value_decimal"])==Decimal("0.234"),pv
        assert pv["observed_at_utc"]==module.serialize(production_at),pv
    shifted=archive_frame("prior",production_at+timedelta(microseconds=1))
    assert Decimal(shifted["devices"][0]["values"]["pv_power"]["value_decimal"])==Decimal("0.235")
    old=archive_frame("prior",production_at-timedelta(microseconds=1))
    assert Decimal(old["devices"][0]["values"]["pv_power"]["value_decimal"])==Decimal("0.230")
    assert "pv_power" not in old["devices"][1]["values"]
    print("INTEGRATION_MYSQL_V89_PRODUCTION_CURSOR_REGRESSION=PASS")
    null=archive_frame("prior",datetime(2026,10,25,1,0,0,1))
    assert all(d["values"]["pv_power"]["value_decimal"] is None for d in null["devices"])
print("INTEGRATION_MYSQL_V89_CURSOR_ORACLE_AND_ADJACENT_MICROSECONDS=PASS")


with patch.object(module, "selected_overview_device_id", return_value=2), patch.object(module, "one", side_effect=one), patch.object(module, "rows", side_effect=query):
    with module.app.test_request_context("/api/v1/energy?period=day"):
        data = grid_load_routes.energy().get_json()
        items = {r["key"]: r for r in data["counters"]}
        assert items["pv_energy_total"]["value"] is not None, (data,items)
        assert Decimal(items["pv_energy_total"]["value"]) == Decimal("3.2"), items
        assert items["grid_import_total"]["value"] is None, items
        assert items["grid_import_total"]["decreases"] == 1
        assert data["start"] == "2026-11-24T22:00:00Z", data
    # Generated archival values must never become accepted counter energy.
    with module.app.test_request_context("/api/v1/energy?period=range&start=2026-10-25T04:00:00Z&end=2026-10-25T06:00:00Z"):
        generated = {r["key"]: r for r in grid_load_routes.energy().get_json()["counters"]}
        assert generated["pv_energy_total"]["samples"] == 2, generated
        assert generated["pv_energy_total"]["value"] is None, generated
        assert generated["grid_import_total"]["value"] is None, generated
    with module.app.test_request_context("/api/v1/latest?keys=pv_energy_total,grid_import_total"):
        result = core_routes.latest().get_json()
        assert Decimal(result["values"]["pv_energy_total"]["value_decimal"]) == Decimal("13.7")
        assert Decimal(result["values"]["grid_import_total"]["value_decimal"]) == Decimal("4")
    with module.app.test_request_context("/api/v1/history?key=pv_energy_total&hours=24&anchor=latest"):
        data = core_routes.history().get_json()
        assert len(data["points"]) == 3, data
    from datetime import timedelta
    start=datetime(2026,11,24,12,30,0,123456)
    end=start+timedelta(seconds=1199)
    overview=module.chart_points(2,"ci_dense_signal",start,end)
    assert overview["resolution"]=="extrema" and overview["sample_count"]==1200, overview["sample_count"]
    points=overview["points"]
    assert len(points)<=960
    assert max(Decimal(r["value_decimal"]) for r in points)==Decimal("10000")
    assert min(Decimal(r["value_decimal"]) for r in points)==Decimal("-9000")
    assert points[0]["observed_at_utc"]==module.serialize(start)
    assert points[-1]["observed_at_utc"]==module.serialize(end)
    packed=module.compact_chart_points(overview)
    assert [dict(zip(packed["columns"],r)) for r in packed["points"]]==points
    import json
    print("INTEGRATION_MYSQL_V71_CHART_WIRE=PASS",len(json.dumps(overview)),len(json.dumps(packed)))
    # Reproduce both slots through the real full and compact API queries.
    # Verify the exact composite-key plan and wire parity with the original
    # SQL (without the hint), not just a string check in a unit test.
    checked=[]
    def indexed_query(sql, params=()):
        got=query(sql,params)
        if "rakurs_samples AS m FORCE INDEX (PRIMARY)" in sql:
            plan=query("EXPLAIN "+sql,params)
            matches=[r for r in plan if r.get("table")=="m"]
            if matches:
                assert all(r["key"]=="PRIMARY" and int(r["key_len"])>=16 for r in matches),plan
            else:
                # For provably empty intervals MySQL may reduce the query to
                # an impossible range before accessing table m at all.
                assert not got or got==[{"n":"0"}],plan
            old=sql.replace(" FORCE INDEX (PRIMARY)","").replace("STRAIGHT_JOIN","JOIN")
            assert got==query(old,params),sql
            checked.append(sql)
        return got
    def indexed_one(sql,params=()):
        data=indexed_query(sql,params)
        return data[0] if data else None
    with patch.object(module,"rows",side_effect=indexed_query),patch.object(module,"one",side_effect=indexed_one):
        for did,low,high in ((2,-9000,10000),(3,-18000,20000)):
            with patch.object(module,"selected_overview_device_id",return_value=did):
                with module.app.test_request_context("/api/v1/history?key=ci_dense_signal&hours=24&anchor=latest&resolution=auto"):
                    # Freeze the same anchor as the dense fixture; the other
                    # tests above check the real latest-device archive query.
                    with patch.object(module,"device_archive_end",return_value=end):
                        full=core_routes.history().get_json()
                with module.app.test_request_context("/api/v1/history?key=ci_dense_signal&hours=24&anchor=latest&resolution=auto&format=compact-v1"):
                    with patch.object(module,"device_archive_end",return_value=end):
                        compact=core_routes.history().get_json()
                assert full["primary_device_id"]==compact["primary_device_id"]==did
                assert full["sample_count"]==1200 and full["resolution"]=="extrema"
                assert [dict(zip(compact["columns"],r)) for r in compact["points"]]==full["points"]
                nums=[Decimal(r["value_decimal"]) for r in full["points"] if r["value_decimal"] is not None]
                assert min(nums)==low and max(nums)==high
                if did==3: assert full["points"][0]["value_decimal"] is None
                # A small interval uses the raw path with a valid zero and
                # distinct boundary NULL; neither is substituted for the other.
                raw=module.chart_points(did,"ci_dense_signal",start,start+timedelta(seconds=10))
                assert raw["sample_count"]==11 and raw["resolution"]=="raw"
                assert any(r["value_decimal"] is not None and Decimal(r["value_decimal"])==0 for r in raw["points"])
                absent=module.chart_points(did,"ci_dense_signal",end+timedelta(days=1),end+timedelta(days=2))
                assert absent["sample_count"]==0 and absent["points"]==[]
    assert len(checked)>=12,len(checked)
    print("INTEGRATION_MYSQL_TWO_DEYE_INDEXED_HISTORY=PASS",len(checked))
    # The real incident is the shared latest timestamp lookup, not the chart
    # bucket query. Check the new constant-key MIN/MAX operation against an
    # independent unbounded MAX on this disposable archive only.
    anchor_plans=[]
    def anchor_one(sql,params=()):
        assert sql.count("WHERE device_id=%s AND signal_id=%s")==len(params)//2
        assert len(params)%2==0 and 0<len(params)<=64
        plan=query("EXPLAIN "+sql,params)
        samples=[r for r in plan if r.get("table")=="rakurs_samples"]
        assert all(r["key"]=="PRIMARY" and int(r["key_len"])>=16 and
                   r["type"] not in ("ALL","index") for r in samples),plan
        if not samples:
            assert any("optimized away" in (r.get("Extra") or "").lower() or
                       "min/max" in (r.get("Extra") or "").lower() or
                       "impossible" in (r.get("Extra") or "").lower() for r in plan),plan
        anchor_plans.append(plan)
        return one(sql,params)
    total_signals=int(one("SELECT COUNT(*) AS n FROM rakurs_signals")["n"])
    for did in (2,3,99999):
        expected=one("SELECT MAX(observed_at_utc) AS stamp FROM rakurs_samples WHERE device_id=%s",(did,))["stamp"]
        before=len(anchor_plans)
        with patch.object(module,"rows",side_effect=query),patch.object(module,"one",side_effect=anchor_one):
            actual=module.device_archive_end(did)
        assert actual==expected,(did,actual,expected)
        assert len(anchor_plans)-before==(total_signals+31)//32
    print("INTEGRATION_MYSQL_ARCHIVE_ANCHOR_EXACT_CONSTANT_KEYS=PASS",len(anchor_plans))


    from urllib.parse import urlencode
    params={"key":"ci_dense_signal","start":module.serialize(start),"end":module.serialize(end)}
    with module.app.test_request_context("/api/v1/history/range?"+urlencode(params)):
        first=weather_pv_routes.history_range().get_json()
    assert len(first["points"])==1000 and first["truncated"]
    params["before"]=first["next_before"]
    with module.app.test_request_context("/api/v1/history/range?"+urlencode(params)):
        second=weather_pv_routes.history_range().get_json()
    assert len(second["points"])==200 and not second["truncated"]
    assert len({r["observed_at_utc"] for r in first["points"]+second["points"]})==1200
with patch.object(module,"rows",side_effect=query),module.app.test_request_context():
    buckets=module.profile_bounds(datetime(2026,10,25),"day")
    assert len(buckets)==25
    requests=[(2,["pv_energy_total","grid_import_total"]),(3,["pv_energy_total"])]
    old=module.hourly_counter_batch_rows(requests,buckets)
    new=module.heatmap_range_rows(requests,buckets)
    order=lambda r:(int(r["device_id"]),int(r["bucket"]),r["signal_key"],r["unit"])
    def normalized(data):
        return sorted([{**r,**{k:Decimal(r[k]) if r[k] is not None else None for k in ("n","valid_n","opening","closing","decreases","max_gap_us")}} for r in data],key=order)
    assert old and normalized(old)==normalized(new),(old,new)
    assert any(int(r["n"])>int(r["valid_n"]) for r in new),"V71 null fixture missing"
    # Isolated pair in a single hour: the maximum gap must actually be 1 us.
    pair=[r for r in new if r["first_at"]==datetime(2026,10,25,6,10)]
    assert len(pair)==3 and all(int(r["n"])==2 and int(r["max_gap_us"])==1 and int(r["decreases"])==0 for r in pair),("V71 microsecond/gap isolation",pair)
    assert any(int(r["decreases"])==1 for r in new),"V71 reset fixture missing"
    invalid=[r for r in new if r["first_at"]==datetime(2026,10,25,4,10)]
    assert len(invalid)==3 and all(int(r["valid_n"])==0 and r["opening"] is None and r["closing"] is None for r in invalid),("Generated counters accepted",invalid)
    assert all(int(r["valid_n"])==2 and Decimal(r["opening"])<Decimal(r["closing"]) for r in pair),("Valid counter pair not recognized",pair)
    assert all(int(r["decreases"])<=1 for r in new),"V71 cross-hour false reset"
    assert {int(r["device_id"]) for r in new}=={2,3}
    previous=module.profile_bounds(datetime(2026,10,24),"day")
    offset=len(previous)
    segmented=module.hourly_counter_segment_rows([(2,["pv_energy_total"],0),(2,["grid_import_total"],offset),(3,["pv_energy_total"],offset)],previous+buckets)
    daily=[{**r,"bucket":str(int(r["bucket"])-offset)} for r in segmented if int(r["bucket"])>=offset]
    assert normalized(old)==normalized(daily),"V72 segmented day parity"
    baseline=[{**r,"device_id":"2"} for r in module.hourly_counter_rows(2,["pv_energy_total"],previous)]
    actual=[r for r in segmented if int(r["bucket"])<offset and r["device_id"]=="2" and r["signal_key"]=="pv_energy_total"]
    assert len(baseline)>=2 and normalized(baseline)==normalized(actual),"V72 causal history parity"
    # Other channels may contribute only the single exact midnight boundary
    # to the preceding bucket. No earlier samples may enter their range.
    boundary_only=[r for r in segmented if int(r["bucket"])<offset and (r["device_id"],r["signal_key"])!=("2","pv_energy_total")]
    assert len(boundary_only)==2 and all(r["first_at"]==r["last_at"]==buckets[0][0] and int(r["n"])==1 for r in boundary_only),"V72 unrelated history leaked"
    print("INTEGRATION_MYSQL_V72_SEGMENTED_COUNTERS=PASS")
    for ids in ([{"id":2}],[{"id":2},{"id":3}]):
        lo,hi=buckets[0][0],buckets[-1][1]
        old_samples=module.analytics_sample_rows(ids,["pv_power"],lo,hi,legacy=True)
        new_samples=module.analytics_sample_rows(ids,["pv_power"],lo,hi)
        sample_order=lambda r:(r["t"],r["device_id"],r["signal_key"],str(r["v"]))
        assert old_samples and sorted(old_samples,key=sample_order)==sorted(new_samples,key=sample_order)
        with patch.object(module,"INVERTER_ANALYTICS_LIMIT",3):
            assert len(module.analytics_sample_rows(ids,["pv_power"],lo,hi))==4
print("INTEGRATION_MYSQL_V71_EXACT_BOUNDARIES_AND_BOUNDED_SAMPLES=PASS")
print("INTEGRATION_MYSQL_ADAPTIVE_HISTORY_AND_RAW_CURSOR=PASS")
print("INTEGRATION_MYSQL_ANALYTICS_COUNTERS_BATCH_LATEST_AND_ARCHIVE=PASS")
# Additional synthetic polls only in the isolated disposable CI container.
from manual_rakurs_v166_trace import ArchiveReader
from standalone.archive_integrity import extended_outcome
fixture_sql="""
INSERT INTO rakurs_signals(signal_key,label_uk,unit,verified,verification_note)
VALUES ('bms_20_cycles','cycles','',0,'CI fixture'),('bms_20_soh','soh','%',0,'CI fixture'),
       ('bms_20_cell_64_voltage','voltage','V',0,'CI fixture'),('bms_20_cell_65_voltage','outside','V',0,'CI fixture'),
       ('bms_20_min_cell_voltage','min','V',0,'CI fixture'),('bms_20_max_cell_voltage','max','mV',0,'CI fixture');
INSERT INTO rakurs_signals(signal_key,label_uk,unit,verified,verification_note)
WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<60)
SELECT CONCAT('bms_19_cell_',n,'_voltage'),'absent','V',0,'CI fixture' FROM seq;
SET @bms='2026-12-07 13:01:02.654321';
INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
SELECT 2,id,@bms,@bms,CASE signal_key WHEN 'bms_20_min_cell_voltage' THEN 3.31
  WHEN 'bms_20_max_cell_voltage' THEN 3350 WHEN 'bms_20_cycles' THEN 0 ELSE 3.33 END,'good','ci_fixture'
FROM rakurs_signals WHERE signal_key LIKE 'bms!_20!_%' ESCAPE '!';
INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
SELECT 2,id,@bms+INTERVAL 1 MICROSECOND,@bms+INTERVAL 1 MICROSECOND,99,'generated','ci_fixture'
FROM rakurs_signals WHERE signal_key='bms_20_soh';
SET @t='2026-12-07 15:03:02.012345';
INSERT INTO rakurs_modbus_poll_runs
(device_id,poll_uid,observed_at_utc,transport,slave_id,status,quality,ingest_source,
 request_count,response_count,exception_count,created_at_utc)
VALUES (2,'ci_extended_word',@t,'gateway',2,'complete','good','rakurs_full_scan',1,1,0,@t);
SET @ok=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_frames
(poll_id,device_id,sequence_no,captured_at_utc,function_code,start_address,requested_count,status,request_bytes,response_bytes)
VALUES (@ok,2,1,@t,3,10048,1,'ok',UNHEX('0203274000018f59'),UNHEX('0203020000fc44'));
SET @f=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_register_samples
(poll_id,frame_id,device_id,observed_at_utc,function_code,register_address,raw_uint16,quality,ingest_source)
VALUES (@ok,@f,2,@t,3,10048,0,'good','rakurs_full_scan');
INSERT INTO rakurs_modbus_poll_runs
(device_id,poll_uid,observed_at_utc,transport,slave_id,status,quality,ingest_source,
 request_count,response_count,exception_count,created_at_utc)
VALUES (2,'ci_extended_timeout',@t,'gateway',2,'partial','partial','rakurs_full_scan',1,0,1,@t);
SET @failed=LAST_INSERT_ID();
INSERT INTO rakurs_modbus_frames
(poll_id,device_id,sequence_no,captured_at_utc,function_code,start_address,requested_count,status,request_bytes,error_code)
VALUES (@failed,2,1,@t,3,10056,1,'timeout',UNHEX('0203274800010e9b'),'TCP_RECEIVE_TIMEOUT');
INSERT INTO rakurs_modbus_poll_fingerprints(poll_id,payload_sha256,created_at_utc)
VALUES (@ok,REPEAT('c',64),@t),(@failed,REPEAT('d',64),@t);
"""
subprocess.run(["docker","exec","-i",os.environ["RAKURS_CI_CONTAINER"],"mysql","-uroot",
                "-p"+os.environ["RAKURS_CI_PASSWORD"],"rakurs"],input=fixture_sql,text=True,check=True)
def archive_query(sql,params):
    # mysql --batch --raw is a text transport. Keep binary columns out of TSV.
    sql=sql.replace("f.request_bytes,f.response_bytes",
                    "HEX(f.request_bytes) AS request_bytes,HEX(f.response_bytes) AS response_bytes")
    records=query(sql,params)
    for r in records:
        for k,v in r.items():
            if v is None or k in ("transport","ingest_source","quality","status","frame_status","error_code","observed_at_utc","frame_digest"):
                continue
            if k in ("request_bytes","response_bytes"):
                r[k]=bytes.fromhex(v)
            elif k=="captured_at_utc":
                r[k]=datetime.fromisoformat(v)
            else:
                r[k]=int(v)
    return records
reader=ArchiveReader(archive_query)
cut=datetime(2026,12,7,15,3,2,12345)
index,totals=reader.candidates(cut,cut+timedelta(microseconds=1))
assert len(index)==2 and totals[2]["2026-12-07"]==2
assert [extended_outcome(r,2) for r in sorted(reader.records(index),key=lambda r:r["frame_id"])]==["ok","TCP_RECEIVE_TIMEOUT"]
assert not reader.candidates(cut-timedelta(microseconds=1),cut)[0]
print("INTEGRATION_MYSQL_V166_ARCHIVE_EXACT_REPLAY=PASS")
# The isolated history fixture uses device ID 2. Master selection is tested separately.
def bms_query(sql,params):
    result=query(sql,params)
    for row in result:
        for k in ("id","device_id","signal_id"):
            if k in row:
                row[k]=int(row[k])
    return result
with patch.object(module,"bms_archive_master",return_value=dict(id=2,device_key="fixture")),patch.object(module,"rows",side_effect=bms_query),patch.object(module,"one",side_effect=one):
    with module.app.test_request_context("/api/v1/bms/cells?scope=modules-v1"):
        data=battery_routes.bms_cells().get_json()
        assert (data["catalog_count"],data["without_sample"],data["observed"])==(65,60,5),data
        assert data["groups"]==[20] and data["excluded"]=={"quality":1},data
        assert Decimal(data["values"]["bms_20_cycles"]["value_decimal"])==0
        assert "bms_20_cell_65_voltage" not in data["values"]
    with module.app.test_request_context("/api/v1/bms/history?start=2026-12-07T13:00:00Z&end=2026-12-07T14:00:00Z"):
        peak=battery_routes.battery_history().get_json()["peak"]
        assert Decimal(peak["spread"])==40 and peak["stamp"]=="2026-12-07T13:01:02.654321Z",peak
print("INTEGRATION_MYSQL_V166_BMS_GROUPS=PASS")

PY


# Verify the exact shared-signal migration, including refusal of measured rows,
# repeatability and preservation of the other signals, in isolated MySQL only.
query <<'SQL'
INSERT INTO rakurs_signals(signal_key,label_uk,unit,verified,verification_note)
VALUES ('load_power','Load','кВт',0,'CI fixture'),('battery_soc','SOC','%',0,'CI fixture');
INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source)
SELECT d.id,s.id,'2026-11-25 00:16:18.000786','2026-11-25 00:16:18',
 CASE WHEN s.signal_key='load_power' THEN IF(d.id=2,6.4,6.816) ELSE IF(d.id=2,72,73.8) END,
 'generated','rakurs_preview_history'
FROM rakurs_devices d CROSS JOIN rakurs_signals s WHERE s.signal_key IN ('load_power','battery_soc');
SQL
# The CI history fixture has precisely two archive members, polling disabled.
for attempt in 1 2; do
  output="$(query < "$ROOT/deploy/rakurs/standalone/sync_shared_archive.sql")"
  echo "$output"
  grep -Fq 'SHARED_ARCHIVE_SYNC=PASS' <<<"$output"
done
actual="$(query -N -B --execute="SELECT CONCAT(s.signal_key,':',a.value_decimal,':',b.value_decimal) FROM rakurs_samples a JOIN rakurs_samples b ON b.device_id=3 AND a.signal_id=b.signal_id AND a.observed_at_utc=b.observed_at_utc JOIN rakurs_signals s ON s.id=a.signal_id WHERE a.device_id=2 AND s.signal_key IN ('load_power','battery_soc') ORDER BY s.signal_key")"
test "$actual" = $'battery_soc:72.000000000:72.000000000\nload_power:6.400000000:6.400000000'
# Refuse if raw/physical data enters the target, even when a difference exists.
query --execute="UPDATE rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id SET m.quality='measured',m.value_decimal=75 WHERE m.device_id=3 AND s.signal_key='battery_soc'"
if query < "$ROOT/deploy/rakurs/standalone/sync_shared_archive.sql" >/dev/null 2>&1; then
  echo 'SHARED_ARCHIVE_PHYSICAL_GUARD=FAIL';exit 2
fi
test "$(query -N -B --execute="SELECT m.value_decimal FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id WHERE m.device_id=3 AND s.signal_key='battery_soc'")" = '75.000000000'
echo 'SHARED_ARCHIVE_MYSQL_TRANSACTION_AND_GUARDS=PASS'
