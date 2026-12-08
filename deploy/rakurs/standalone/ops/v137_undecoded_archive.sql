-- RAKURS V137: live read-only catalog of retained but not decoded Modbus data.
-- MySQL 8.0. Apply as authorized DBA, in database rakurs.
-- No copy, UPDATE, DELETE, checkpoint reset, synthetic values or hardware I/O.
-- SQL SECURITY INVOKER: does not grant access to underlying archive tables.
-- Always restrict diagnostic queries by device/time or frame_id.
-- Current mapping revision semantics: obsolete evidence is not current decoding.
CREATE OR REPLACE SQL SECURITY INVOKER VIEW rakurs_undecoded_fields_v137 AS
SELECT f.id AS frame_id, p.id AS poll_id, p.device_id,
       f.captured_at_utc AS observed_at_utc, f.function_code,
       f.start_address AS frame_start_address, f.requested_count,
       b.field_id, mf.field_key, b.start_address AS field_start_address,
       b.word_count, JSON_EXTRACT(b.rule_json,'$.word_offsets') AS word_offsets,
       b.mapping_revision, 'missing_current_evidence' AS decode_state
FROM rakurs_modbus_frames f
JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id
JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
JOIN rakurs_devices d ON d.id=p.device_id
JOIN rakurs_decoder_bindings b ON b.device_id=p.device_id
  AND b.serial_number=d.serial_number AND b.enabled=1
  AND b.function_code=f.function_code
  AND b.start_address>=f.start_address
  AND b.start_address+COALESCE(
    CAST(JSON_UNQUOTE(JSON_EXTRACT(b.rule_json,'$.word_offsets[last]')) AS UNSIGNED)+1,
    b.word_count)<=f.start_address+f.requested_count
JOIN rakurs_modbus_fields mf ON mf.id=b.field_id
WHERE f.status='ok' AND p.quality='good' AND f.function_code IN (3,4)
  AND p.slave_id=p.device_id
  AND p.transport IN ('gateway','modbus-tcp')
  AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan')
  AND NOT EXISTS (
    SELECT 1 FROM rakurs_decoded_evidence e
    JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id
      AND s.field_id=e.field_id AND s.observed_at_utc=e.observed_at_utc
      AND s.quality='good' AND s.ingest_source='rakurs_verified_decoder'
    WHERE e.frame_id=f.id AND e.poll_id=p.id AND e.device_id=p.device_id
      AND e.observed_at_utc=f.captured_at_utc AND e.field_id=b.field_id
      AND e.mapping_revision=b.mapping_revision AND e.signal_id <=> b.signal_id
  );

-- A word is uncovered if NO current decoded field consumes that exact word.
-- Sparse binding offsets are respected; a hole between offsets is not decoded.
-- A word can still be used by multiple fields: use the field view above to
-- find missing fields even when another decoded field consumed the same word.
CREATE OR REPLACE SQL SECURITY INVOKER VIEW rakurs_undecoded_registers_v137 AS
SELECT r.device_id,r.poll_id,r.frame_id,r.observed_at_utc,r.function_code,
       r.register_address,r.raw_uint16,r.quality,r.ingest_source,
       'no_current_decoded_word_evidence' AS decode_state
FROM rakurs_modbus_register_samples r
JOIN rakurs_modbus_frames f ON f.id=r.frame_id AND f.poll_id=r.poll_id
  AND f.device_id=r.device_id AND f.captured_at_utc=r.observed_at_utc
  AND f.function_code=r.function_code
JOIN rakurs_modbus_poll_runs p ON p.id=r.poll_id AND p.device_id=r.device_id
JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
JOIN rakurs_devices d ON d.id=r.device_id
WHERE f.status='ok' AND r.quality='good' AND p.quality='good'
  AND r.function_code IN (3,4) AND p.slave_id=p.device_id
  AND p.transport IN ('gateway','modbus-tcp')
  AND r.ingest_source=p.ingest_source
  AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan')
  AND NOT EXISTS (
    SELECT 1 FROM rakurs_decoded_evidence e
    JOIN rakurs_decoder_bindings b ON b.device_id=e.device_id
      AND b.field_id=e.field_id AND b.mapping_revision=e.mapping_revision
      AND b.signal_id <=> e.signal_id AND b.enabled=1
      AND b.serial_number=d.serial_number AND b.function_code=r.function_code
    JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id
      AND s.field_id=e.field_id AND s.observed_at_utc=e.observed_at_utc
      AND s.quality='good' AND s.ingest_source='rakurs_verified_decoder'
    WHERE e.frame_id=r.frame_id AND e.poll_id=r.poll_id
      AND e.device_id=r.device_id AND e.observed_at_utc=r.observed_at_utc
      AND r.register_address>=b.start_address
      AND (
        (JSON_EXTRACT(b.rule_json,'$.word_offsets') IS NULL
          AND r.register_address<b.start_address+b.word_count)
        OR JSON_CONTAINS(JSON_EXTRACT(b.rule_json,'$.word_offsets'),
          CAST(CAST(r.register_address AS SIGNED)-CAST(b.start_address AS SIGNED) AS JSON))
      )
  );
