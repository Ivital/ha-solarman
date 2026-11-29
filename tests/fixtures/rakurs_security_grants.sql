-- CI-only fixture permissions deliberately exclude UPDATE on topology and samples.
CREATE USER 'rakurs_ci_web'@'%' IDENTIFIED BY 'ci-only-test-password';
GRANT SELECT ON rakurs_security.* TO 'rakurs_ci_web'@'%';
GRANT INSERT,UPDATE ON rakurs_security.rakurs_login_attempts TO 'rakurs_ci_web'@'%';
GRANT UPDATE (last_login_at_utc,session_version) ON rakurs_security.rakurs_users TO 'rakurs_ci_web'@'%';
GRANT SELECT,INSERT,UPDATE ON rakurs_security.rakurs_device_settings TO 'rakurs_ci_web'@'%';
GRANT SELECT,UPDATE ON rakurs_security.rakurs_poll_settings TO 'rakurs_ci_web'@'%';
GRANT INSERT (device_key,kind,model,serial_number,created_at_utc) ON rakurs_security.rakurs_devices TO 'rakurs_ci_web'@'%';
GRANT UPDATE (model,serial_number) ON rakurs_security.rakurs_devices TO 'rakurs_ci_web'@'%';
GRANT INSERT ON rakurs_security.rakurs_parallel_members TO 'rakurs_ci_web'@'%';

GRANT UPDATE (last_used_step) ON rakurs_security.rakurs_user_mfa TO 'rakurs_ci_web'@'%';
GRANT UPDATE (consumed_at_utc) ON rakurs_security.rakurs_mfa_recovery TO 'rakurs_ci_web'@'%';
