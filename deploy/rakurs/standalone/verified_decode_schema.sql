-- Separate, read-only-to-raw-archive decoder. No automatic approval of profile fields.
-- Apply only after full backup. Existing device and catalog IDs remain unchanged.
CREATE TABLE IF NOT EXISTS rakurs_decoder_bindings (
 device_id BIGINT UNSIGNED NOT NULL,
 field_id BIGINT UNSIGNED NOT NULL,
 signal_id BIGINT UNSIGNED NULL,
 serial_number VARCHAR(160) NOT NULL,
 mapping_revision CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
 function_code TINYINT UNSIGNED NOT NULL,
 start_address SMALLINT UNSIGNED NOT NULL,
 word_count TINYINT UNSIGNED NOT NULL,
 rule_json JSON NOT NULL,
 identity_words_json JSON NOT NULL,
 identity_variants_json JSON NULL,
 evidence_note TEXT NOT NULL,
 approved_at_utc DATETIME(6) NOT NULL,
 enabled TINYINT(1) NOT NULL DEFAULT 0,
 PRIMARY KEY(device_id,field_id),
 UNIQUE KEY uq_decoder_signal(device_id,signal_id),
 KEY ix_decoder_frame(device_id,function_code,start_address,word_count),
 CONSTRAINT fk_decoder_device FOREIGN KEY(device_id) REFERENCES rakurs_devices(id),
 CONSTRAINT fk_decoder_field FOREIGN KEY(field_id) REFERENCES rakurs_modbus_fields(id),
 CONSTRAINT fk_decoder_signal FOREIGN KEY(signal_id) REFERENCES rakurs_signals(id),
 CONSTRAINT ck_decoder_fc CHECK(function_code IN (3,4)),
 CONSTRAINT ck_decoder_width CHECK(word_count BETWEEN 1 AND 8)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS rakurs_decoded_evidence (
 device_id BIGINT UNSIGNED NOT NULL,
 field_id BIGINT UNSIGNED NOT NULL,
 observed_at_utc DATETIME(6) NOT NULL,
 poll_id BIGINT UNSIGNED NOT NULL,
 frame_id BIGINT UNSIGNED NOT NULL,
 signal_id BIGINT UNSIGNED NULL,
 mapping_revision CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
 PRIMARY KEY(device_id,field_id,observed_at_utc),
 KEY ix_decoder_evidence_signal(device_id,signal_id,observed_at_utc),
 CONSTRAINT fk_decoder_evidence_sample FOREIGN KEY(device_id,field_id,observed_at_utc)
 REFERENCES rakurs_modbus_field_samples(device_id,field_id,observed_at_utc),
 CONSTRAINT fk_decoder_evidence_poll FOREIGN KEY(poll_id) REFERENCES rakurs_modbus_poll_runs(id),
 CONSTRAINT fk_decoder_evidence_frame FOREIGN KEY(frame_id) REFERENCES rakurs_modbus_frames(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS rakurs_decoder_progress (
 id TINYINT UNSIGNED NOT NULL PRIMARY KEY,
 last_poll_id BIGINT UNSIGNED NOT NULL DEFAULT 0,
 updated_at_utc DATETIME(6) NULL,
 CONSTRAINT ck_decoder_progress CHECK(id=1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
INSERT IGNORE INTO rakurs_decoder_progress(id) VALUES(1);
-- No GRANT to rakurs_ingest or rakurs_web. Provision a dedicated TLS-only
-- decoder account separately, with SELECT on the exact input/catalog tables,
-- INSERT on decoded samples/evidence, and UPDATE only on its checkpoint.
-- No bindings are inserted: each mapping requires device-specific evidence.
