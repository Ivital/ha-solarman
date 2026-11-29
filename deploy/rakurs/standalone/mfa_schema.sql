-- Apply separately as a database administrator before enabling MFA.
-- No measurement tables, no default users, no plaintext TOTP secrets.
CREATE TABLE IF NOT EXISTS rakurs_user_mfa (
  user_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  secret_ciphertext VARBINARY(512) NOT NULL,
  last_used_step BIGINT UNSIGNED NULL,
  CONSTRAINT fk_rakurs_mfa_user FOREIGN KEY (user_id) REFERENCES rakurs_users(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS rakurs_mfa_recovery (
  user_id BIGINT UNSIGNED NOT NULL,
  code_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  consumed_at_utc DATETIME(6) NULL,
  PRIMARY KEY (user_id, code_hash),
  CONSTRAINT fk_rakurs_recovery_user FOREIGN KEY (user_id) REFERENCES rakurs_users(id)
) ENGINE=InnoDB;
