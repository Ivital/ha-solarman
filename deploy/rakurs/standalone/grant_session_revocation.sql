-- Execute ONLY as the existing database owner, on the Rakurs database host.
-- Idempotent, additive column grant. No table/data/telemetry changes.
GRANT UPDATE (session_version) ON rakurs.rakurs_users TO 'rakurs_web'@'192.168.5.31';
