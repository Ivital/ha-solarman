USE rakurs;
-- MySQL 8.0.45. Save the generated password directly in the local secret prompt.
CREATE USER IF NOT EXISTS 'rakurs_import'@'192.168.5.31' IDENTIFIED BY RANDOM PASSWORD REQUIRE SSL;
CREATE TABLE IF NOT EXISTS rakurs_import_batches (
  sha256 CHAR(64) CHARACTER SET ascii PRIMARY KEY,
  filename VARCHAR(200) NOT NULL, options_json JSON NOT NULL,
  user_id BIGINT UNSIGNED NOT NULL, row_count INT UNSIGNED NOT NULL,
  created_utc DATETIME(6) NOT NULL, INDEX (created_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS rakurs_import_values (
  sample_key CHAR(64) CHARACTER SET ascii PRIMARY KEY,
  batch_sha256 CHAR(64) CHARACTER SET ascii NOT NULL,
  fingerprint CHAR(64) CHARACTER SET ascii NOT NULL,
  source_kind ENUM('archive','export') NOT NULL,
  device_id BIGINT UNSIGNED NOT NULL, observed_at_utc DATETIME(6) NOT NULL,
  metric VARCHAR(190) NOT NULL, value_text VARCHAR(512) NOT NULL,
  value_decimal DECIMAL(32,12), original_json JSON, source_row INT UNSIGNED NOT NULL,
  FOREIGN KEY (batch_sha256) REFERENCES rakurs_import_batches(sha256),
  INDEX (device_id,metric,observed_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- Only the import account receives these two table grants.
GRANT SELECT, INSERT ON rakurs.rakurs_import_batches TO 'rakurs_import'@'192.168.5.31';
GRANT SELECT, INSERT ON rakurs.rakurs_import_values TO 'rakurs_import'@'192.168.5.31';
SHOW GRANTS FOR 'rakurs_import'@'192.168.5.31';
