-- Additive operator migration. Run as DBA on rakurs; no history changes.
CREATE TABLE IF NOT EXISTS rakurs_poll_manual (
  id TINYINT UNSIGNED NOT NULL PRIMARY KEY,
  request_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
  device_id BIGINT UNSIGNED NULL,
  state ENUM('idle','queued','running','complete','failed','cancelled') NOT NULL DEFAULT 'idle',
  requested_at_utc DATETIME(6) NULL,
  started_at_utc DATETIME(6) NULL,
  finished_at_utc DATETIME(6) NULL,
  last_error VARCHAR(96) NULL,
  worker_seen_utc DATETIME(6) NULL,
  CONSTRAINT ck_rakurs_poll_manual_id CHECK (id=1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
INSERT IGNORE INTO rakurs_poll_manual(id) VALUES (1);
GRANT SELECT, UPDATE (request_id,device_id,state,requested_at_utc,started_at_utc,finished_at_utc,last_error)
  ON rakurs.rakurs_poll_manual TO 'rakurs_web'@'192.168.5.31';
GRANT SELECT, UPDATE (state,started_at_utc,finished_at_utc,last_error,worker_seen_utc)
  ON rakurs.rakurs_poll_manual TO 'rakurs_ingest'@'192.168.5.31';
