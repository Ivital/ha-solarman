-- CI-only isolated schema, no production host or users.
CREATE DATABASE rakurs_security CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE rakurs_security;
CREATE TABLE rakurs_devices (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  device_key VARCHAR(128) NOT NULL UNIQUE, kind VARCHAR(40) NOT NULL,
  model VARCHAR(150), serial_number VARCHAR(160), created_at_utc DATETIME(6) NOT NULL
) ENGINE=InnoDB;
CREATE TABLE rakurs_parallel_groups (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY, group_key VARCHAR(128) NOT NULL UNIQUE
) ENGINE=InnoDB;
CREATE TABLE rakurs_parallel_members (
  group_id BIGINT UNSIGNED NOT NULL, device_id BIGINT UNSIGNED NOT NULL,
  slot_no INT NOT NULL, member_kind VARCHAR(32) NOT NULL, parallel_role VARCHAR(32) NOT NULL,
  transport_verified TINYINT NOT NULL DEFAULT 0, member_verified TINYINT NOT NULL DEFAULT 0,
  modbus_address INT NULL,
  UNIQUE KEY uq_slot (group_id,member_kind,slot_no), UNIQUE KEY uq_device (device_id)
) ENGINE=InnoDB;
CREATE TABLE rakurs_modbus_poll_runs (id BIGINT UNSIGNED NOT NULL PRIMARY KEY) ENGINE=InnoDB;
CREATE TABLE rakurs_samples (device_id BIGINT,signal_id BIGINT,observed_at_utc DATETIME(6),
  value_decimal DECIMAL(18,6),PRIMARY KEY(device_id,signal_id,observed_at_utc)) ENGINE=InnoDB;
INSERT INTO rakurs_parallel_groups (group_key) VALUES ('deye_sun20k_parallel_shared_battery');
