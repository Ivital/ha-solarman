-- Explicit DBA step AFTER account provisioning and queue schema acceptance.
-- Accounts must already exist with independently generated credentials and REQUIRE SSL.
-- No grants to primary telemetry, decoder, Modbus or web accounts.
USE rakurs;
GRANT SELECT ON rakurs.rakurs_import_jobs TO 'rakurs_import_worker'@'192.168.5.31';
GRANT UPDATE (phase,state,plan_sha256,lease_token,lease_until_utc,attempt,error_code,updated_utc)
 ON rakurs.rakurs_import_jobs TO 'rakurs_import_worker'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_import_job_steps TO 'rakurs_import_worker'@'192.168.5.31';
GRANT INSERT (batch_sha256,local_day,subsystem,state,updated_utc),
 UPDATE (state,lease_token,lease_until_utc,attempt,error_code,updated_utc)
 ON rakurs.rakurs_import_job_steps TO 'rakurs_import_worker'@'192.168.5.31';
GRANT SELECT (batch_sha256,phase,state,plan_sha256,lease_token,lease_until_utc)
 ON rakurs.rakurs_import_jobs TO 'rakurs_import_dispatch'@'192.168.5.31';
GRANT SELECT (batch_sha256,local_day,subsystem,state,lease_token,lease_until_utc)
 ON rakurs.rakurs_import_job_steps TO 'rakurs_import_dispatch'@'192.168.5.31';
SHOW GRANTS FOR 'rakurs_import_worker'@'192.168.5.31';
SHOW GRANTS FOR 'rakurs_import_dispatch'@'192.168.5.31';
-- Web submit/approve/retry procedures and their execution-only grants are separate.
-- These statements do not revoke pre-existing excess rights: DBA must verify
-- exact grants and account TLS policy before either service is activated.
