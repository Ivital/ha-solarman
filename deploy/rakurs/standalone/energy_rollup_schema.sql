-- Apply only as MySQL administrator after backup and schema review.
-- No change to existing archive tables, grants or users.
CREATE TABLE IF NOT EXISTS rakurs.rakurs_energy_daily_rollups (
    local_day DATE NOT NULL,
    snapshot_utc DATETIME(6) NOT NULL,
    window_end_utc DATETIME(6) NOT NULL,
    source_signature CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    report_json JSON NOT NULL,
    PRIMARY KEY (local_day),
    CONSTRAINT chk_energy_daily_cutoff CHECK (window_end_utc <= snapshot_utc),
    CONSTRAINT chk_energy_daily_signature CHECK (CHAR_LENGTH(source_signature) = 64)
) ENGINE=InnoDB;
-- Provision a dedicated TLS-only writer separately:
-- SELECT, INSERT, UPDATE on rakurs.rakurs_energy_daily_rollups ONLY.
-- Existing web account: SELECT on this table only (if not already granted).
