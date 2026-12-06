-- V97.13.5a. Run once as the existing database administrator.
-- Verify the actual authenticated ingest account before granting SELECT.
-- No change to existing tables, raw frame values, or archive records.
CREATE ALGORITHM=TEMPTABLE
    DEFINER=CURRENT_USER SQL SECURITY DEFINER
    VIEW rakurs.rakurs_extended_scan_history_v1 AS
SELECT device_id, start_address, requested_count,
       MAX(captured_at_utc) AS last_attempt_utc
FROM rakurs.rakurs_modbus_frames
WHERE device_id IN (1,2)
  AND function_code=3
  AND start_address>=10000
  AND requested_count BETWEEN 1 AND 8
  AND start_address+requested_count<=65536
  AND captured_at_utc>=UTC_TIMESTAMP(6)-INTERVAL 7 DAY
  AND captured_at_utc<=UTC_TIMESTAMP(6)
GROUP BY device_id, start_address, requested_count;
-- After verifying account identity and current grants, grant only:
-- GRANT SELECT ON rakurs.rakurs_extended_scan_history_v1
-- TO 'rakurs_ingest'@'192.168.5.31';
-- Rollback after disabling the feature: REVOKE the view grant, DROP VIEW.
