-- First create rakurs_decoder@192.168.5.31 with a unique password and REQUIRE SSL.
-- Use the exact account; never grant privileges to the web or raw collector.
GRANT SELECT ON rakurs.rakurs_decoder_bindings TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_decoder_progress TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_decoded_evidence TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_modbus_fields TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_signals TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_devices TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_parallel_members TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_modbus_poll_runs TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_modbus_frames TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_modbus_poll_fingerprints TO 'rakurs_decoder'@'192.168.5.31';
GRANT SELECT ON rakurs.rakurs_modbus_register_samples TO 'rakurs_decoder'@'192.168.5.31';
GRANT INSERT ON rakurs.rakurs_modbus_field_samples TO 'rakurs_decoder'@'192.168.5.31';
GRANT INSERT ON rakurs.rakurs_samples TO 'rakurs_decoder'@'192.168.5.31';
GRANT INSERT ON rakurs.rakurs_decoded_evidence TO 'rakurs_decoder'@'192.168.5.31';
GRANT UPDATE(last_poll_id,updated_at_utc) ON rakurs.rakurs_decoder_progress TO 'rakurs_decoder'@'192.168.5.31';
