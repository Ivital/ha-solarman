USE rakurs;
-- Explicit DBA migration; do not run automatically during web startup.
-- Roles/credentials are provisioned and accepted separately before deployment.
CREATE TABLE IF NOT EXISTS rakurs_import_jobs (
  batch_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_general_ci PRIMARY KEY,
  requested_by BIGINT UNSIGNED NOT NULL,
  phase ENUM('audit','approval','apply','verify','plan_refresh','refresh','complete') NOT NULL,
  state ENUM('queued','running','waiting','failed','done') NOT NULL,
  plan_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
  lease_token CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
  lease_until_utc DATETIME(6) NULL,
  attempt INT UNSIGNED NOT NULL DEFAULT 0,
  error_code VARCHAR(64) CHARACTER SET ascii NULL,
  created_utc DATETIME(6) NOT NULL,
  updated_utc DATETIME(6) NOT NULL,
  FOREIGN KEY (batch_sha256) REFERENCES rakurs_import_batches(sha256),
  INDEX ix_import_job_claim (state,phase,lease_until_utc,updated_utc),
  CHECK ((state='running' AND lease_token IS NOT NULL AND lease_until_utc IS NOT NULL)
      OR (state<>'running' AND lease_token IS NULL AND lease_until_utc IS NULL)),
  CHECK ((phase='approval' AND state='waiting' AND plan_sha256 IS NOT NULL)
      OR (phase<>'approval' AND state<>'waiting')),
  CHECK ((phase='complete')=(state='done')),
  CHECK (phase<>'apply' OR plan_sha256 IS NOT NULL)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS rakurs_import_job_steps (
  batch_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_general_ci NOT NULL,
  local_day DATE NOT NULL,
  subsystem ENUM('site','energy','mppt','calendar','site_calendar') NOT NULL,
  state ENUM('queued','running','failed','done') NOT NULL,
  lease_token CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
  lease_until_utc DATETIME(6) NULL,
  attempt INT UNSIGNED NOT NULL DEFAULT 0,
  error_code VARCHAR(64) CHARACTER SET ascii NULL,
  updated_utc DATETIME(6) NOT NULL,
  PRIMARY KEY(batch_sha256,local_day,subsystem),
  FOREIGN KEY (batch_sha256) REFERENCES rakurs_import_jobs(batch_sha256),
  INDEX ix_import_step_claim (batch_sha256,state,lease_until_utc,local_day),
  CHECK ((state='running' AND lease_token IS NOT NULL AND lease_until_utc IS NOT NULL)
      OR (state<>'running' AND lease_token IS NULL AND lease_until_utc IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- No grants, CREATE USER, ALTER existing tables, or archive writes here.
