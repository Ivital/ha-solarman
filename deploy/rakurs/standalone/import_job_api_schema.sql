USE rakurs;
-- DBA-only migration, during maintenance before activating worker/API.
-- Explicit locked definer; verify exact grants/account state before deployment.
-- No auto startup DDL.
CREATE TABLE IF NOT EXISTS rakurs_import_job_events (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  batch_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_general_ci NOT NULL,
  event_kind ENUM('job','step') NOT NULL,
  phase VARCHAR(24) CHARACTER SET ascii NOT NULL,
  state VARCHAR(16) CHARACTER SET ascii NOT NULL,
  local_day DATE NULL,
  subsystem VARCHAR(24) CHARACTER SET ascii NULL,
  attempt INT UNSIGNED NOT NULL,
  error_code VARCHAR(64) CHARACTER SET ascii NULL,
  created_utc DATETIME(6) NOT NULL,
  FOREIGN KEY (batch_sha256) REFERENCES rakurs_import_jobs(batch_sha256),
  INDEX ix_import_events_batch (batch_sha256,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE USER IF NOT EXISTS 'rakurs_import_api_definer'@'localhost'
  IDENTIFIED BY RANDOM PASSWORD ACCOUNT LOCK;
GRANT SELECT ON rakurs.rakurs_import_batches TO 'rakurs_import_api_definer'@'localhost';
GRANT SELECT ON rakurs.rakurs_import_values TO 'rakurs_import_api_definer'@'localhost';
GRANT SELECT,INSERT,UPDATE,TRIGGER ON rakurs.rakurs_import_jobs TO 'rakurs_import_api_definer'@'localhost';
GRANT SELECT,UPDATE,TRIGGER ON rakurs.rakurs_import_job_steps TO 'rakurs_import_api_definer'@'localhost';
GRANT SELECT,INSERT ON rakurs.rakurs_import_job_events TO 'rakurs_import_api_definer'@'localhost';

DELIMITER //
CREATE DEFINER='rakurs_import_api_definer'@'localhost' TRIGGER rakurs_import_job_insert_event AFTER INSERT ON rakurs_import_jobs
FOR EACH ROW
BEGIN
  INSERT INTO rakurs_import_job_events
  (batch_sha256,event_kind,phase,state,attempt,error_code,created_utc)
  VALUES (NEW.batch_sha256,'job',NEW.phase,NEW.state,NEW.attempt,NEW.error_code,UTC_TIMESTAMP(6));
END//
CREATE DEFINER='rakurs_import_api_definer'@'localhost' TRIGGER rakurs_import_job_update_event AFTER UPDATE ON rakurs_import_jobs
FOR EACH ROW
BEGIN
  IF OLD.phase<>NEW.phase OR OLD.state<>NEW.state OR OLD.attempt<>NEW.attempt
     OR NOT (OLD.error_code <=> NEW.error_code) THEN
    INSERT INTO rakurs_import_job_events
    (batch_sha256,event_kind,phase,state,attempt,error_code,created_utc)
    VALUES (NEW.batch_sha256,'job',NEW.phase,NEW.state,NEW.attempt,NEW.error_code,UTC_TIMESTAMP(6));
  END IF;
END//
CREATE DEFINER='rakurs_import_api_definer'@'localhost' TRIGGER rakurs_import_step_insert_event AFTER INSERT ON rakurs_import_job_steps
FOR EACH ROW
BEGIN
  INSERT INTO rakurs_import_job_events
  (batch_sha256,event_kind,phase,state,local_day,subsystem,attempt,error_code,created_utc)
  VALUES (NEW.batch_sha256,'step','refresh',NEW.state,NEW.local_day,NEW.subsystem,NEW.attempt,NEW.error_code,UTC_TIMESTAMP(6));
END//
CREATE DEFINER='rakurs_import_api_definer'@'localhost' TRIGGER rakurs_import_step_update_event AFTER UPDATE ON rakurs_import_job_steps
FOR EACH ROW
BEGIN
  IF OLD.state<>NEW.state OR OLD.attempt<>NEW.attempt OR NOT (OLD.error_code <=> NEW.error_code) THEN
    INSERT INTO rakurs_import_job_events
    (batch_sha256,event_kind,phase,state,local_day,subsystem,attempt,error_code,created_utc)
    VALUES (NEW.batch_sha256,'step','refresh',NEW.state,NEW.local_day,NEW.subsystem,NEW.attempt,NEW.error_code,UTC_TIMESTAMP(6));
  END IF;
END//

CREATE DEFINER='rakurs_import_api_definer'@'localhost' PROCEDURE rakurs_import_job_mutate(
  IN p_actor BIGINT UNSIGNED, IN p_batch VARCHAR(64) CHARACTER SET ascii,
  IN p_action VARCHAR(16) CHARACTER SET ascii, IN p_plan VARCHAR(64) CHARACTER SET ascii)
SQL SECURITY DEFINER
MODIFIES SQL DATA
BEGIN
  DECLARE v_owner BIGINT UNSIGNED DEFAULT NULL;
  DECLARE v_rows INT DEFAULT NULL;
  DECLARE v_count INT DEFAULT 0;
  DECLARE v_phase VARCHAR(24) DEFAULT NULL;
  DECLARE v_state VARCHAR(16) DEFAULT NULL;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
  IF p_actor IS NULL OR p_actor=0 OR p_batch IS NULL
     OR NOT REGEXP_LIKE(p_batch,'^[a-f0-9]{64}$','c')
     OR p_action IS NULL OR p_action NOT IN ('enqueue','approve','retry')
     OR (p_action='approve' AND (p_plan IS NULL OR NOT REGEXP_LIKE(p_plan,'^[a-f0-9]{64}$','c')))
     OR (p_action<>'approve' AND p_plan IS NOT NULL) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_REQUEST';
  END IF;
  START TRANSACTION;
  SELECT user_id,row_count INTO v_owner,v_rows FROM rakurs_import_batches
    WHERE sha256=p_batch FOR SHARE;
  IF v_owner IS NULL OR v_owner<>p_actor THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='BATCH_NOT_OWNED';
  END IF;
  IF p_action='enqueue' THEN
    -- Only bounded proof-bearing archive rows, never CSV/XLSX/signal-audit rows.
    -- This is an eligibility filter, not evidence verification.
    SELECT COUNT(*) INTO v_count FROM rakurs_import_values
      WHERE batch_sha256=p_batch AND source_kind='archive'
        AND original_json IS NOT NULL
        AND JSON_UNQUOTE(JSON_EXTRACT(original_json,'$.policy'))='bracket_good_vacant'
        AND JSON_TYPE(JSON_EXTRACT(original_json,'$.proof'))='OBJECT'
        AND JSON_TYPE(JSON_EXTRACT(original_json,'$.frame_id'))='INTEGER';
    IF v_rows NOT BETWEEN 1 AND 1000 OR v_count<>v_rows THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='UNSUPPORTED_ARCHIVE';
    END IF;
    INSERT INTO rakurs_import_jobs
      (batch_sha256,requested_by,phase,state,created_utc,updated_utc)
      VALUES (p_batch,p_actor,'audit','queued',UTC_TIMESTAMP(6),UTC_TIMESTAMP(6))
      ON DUPLICATE KEY UPDATE batch_sha256=rakurs_import_jobs.batch_sha256;
  ELSE
    SELECT phase,state INTO v_phase,v_state FROM rakurs_import_jobs
      WHERE batch_sha256=p_batch AND requested_by=p_actor FOR UPDATE;
    IF v_phase IS NULL THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='JOB_NOT_OWNED';
    END IF;
    IF p_action='approve' THEN
      UPDATE rakurs_import_jobs SET phase='apply',state='queued',error_code=NULL,updated_utc=UTC_TIMESTAMP(6)
        WHERE batch_sha256=p_batch AND requested_by=p_actor AND phase='approval' AND state='waiting'
          AND plan_sha256=p_plan COLLATE ascii_bin;
      IF ROW_COUNT()<>1 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='STALE_APPROVAL'; END IF;
    ELSE
      IF v_state<>'failed' OR v_phase NOT IN ('audit','verify','plan_refresh','refresh') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='JOB_NOT_RETRYABLE';
      END IF;
      IF v_phase='refresh' THEN
        UPDATE rakurs_import_job_steps SET state='queued',error_code=NULL,updated_utc=UTC_TIMESTAMP(6)
          WHERE batch_sha256=p_batch AND state='failed';
        IF ROW_COUNT()=0 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='NO_FAILED_STEPS'; END IF;
      END IF;
      UPDATE rakurs_import_jobs SET state='queued',error_code=NULL,updated_utc=UTC_TIMESTAMP(6)
        WHERE batch_sha256=p_batch;
    END IF;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM rakurs_import_jobs WHERE batch_sha256=p_batch AND requested_by=p_actor) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='JOB_NOT_OWNED';
  END IF;
  COMMIT;
  SELECT batch_sha256,phase,state FROM rakurs_import_jobs WHERE batch_sha256=p_batch AND requested_by=p_actor;
END//

CREATE DEFINER='rakurs_import_api_definer'@'localhost' PROCEDURE rakurs_import_job_read(
  IN p_actor BIGINT UNSIGNED, IN p_batch VARCHAR(64) CHARACTER SET ascii, IN p_after BIGINT UNSIGNED)
SQL SECURITY DEFINER
READS SQL DATA
BEGIN
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
  IF p_actor IS NULL OR p_actor=0 OR p_after IS NULL
    OR (p_batch IS NOT NULL AND NOT REGEXP_LIKE(p_batch,'^[a-f0-9]{64}$','c')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_REQUEST';
  END IF;
  START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
  SELECT batch_sha256,phase,state,IF(phase='approval',plan_sha256,NULL) AS plan_sha256,
    attempt,error_code,created_utc,updated_utc FROM rakurs_import_jobs
    WHERE requested_by=p_actor AND (p_batch IS NULL OR batch_sha256=p_batch)
    ORDER BY updated_utc DESC,batch_sha256 LIMIT 50;
  SELECT s.local_day,s.subsystem,s.state,s.attempt,s.error_code,s.updated_utc
    FROM rakurs_import_job_steps s JOIN rakurs_import_jobs j USING(batch_sha256)
    WHERE j.requested_by=p_actor AND j.batch_sha256=p_batch
    ORDER BY s.local_day,s.subsystem LIMIT 640;
  SELECT e.id,e.event_kind,e.phase,e.state,e.local_day,e.subsystem,e.attempt,e.error_code,e.created_utc
    FROM rakurs_import_job_events e JOIN rakurs_import_jobs j USING(batch_sha256)
    WHERE j.requested_by=p_actor AND j.batch_sha256=p_batch AND e.id>p_after
    ORDER BY e.id LIMIT 101;
  COMMIT;
END//
DELIMITER ;
-- SQL SECURITY DEFINER requires the locked definer to have EXECUTE too.
GRANT EXECUTE ON PROCEDURE rakurs.rakurs_import_job_mutate TO 'rakurs_import_api_definer'@'localhost';
GRANT EXECUTE ON PROCEDURE rakurs.rakurs_import_job_read TO 'rakurs_import_api_definer'@'localhost';

-- Provision dedicated API account separately: grant only EXECUTE on these two
-- procedures. No direct SELECT/INSERT/UPDATE/DELETE on queue/event tables.
-- Do not DROP/recreate live triggers or routines automatically. A second
-- application intentionally fails on existing routines/triggers.
