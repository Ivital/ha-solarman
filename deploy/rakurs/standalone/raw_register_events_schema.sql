-- Additive; install as DBA only after verified backup. No history mutation.
CREATE TABLE IF NOT EXISTS rakurs_register_state (
 device_id BIGINT UNSIGNED NOT NULL,
 register_address SMALLINT UNSIGNED NOT NULL,
 raw_uint16 SMALLINT UNSIGNED NOT NULL,
 observed_at_utc DATETIME(6) NOT NULL,
 poll_id BIGINT UNSIGNED NOT NULL,
 PRIMARY KEY(device_id,register_address),
 CONSTRAINT fk_register_state_device FOREIGN KEY(device_id) REFERENCES rakurs_devices(id),
 CONSTRAINT fk_register_state_poll FOREIGN KEY(poll_id) REFERENCES rakurs_modbus_poll_runs(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
GRANT SELECT, INSERT, UPDATE (raw_uint16,observed_at_utc,poll_id)
 ON rakurs.rakurs_register_state TO 'rakurs_ingest'@'192.168.5.31';
