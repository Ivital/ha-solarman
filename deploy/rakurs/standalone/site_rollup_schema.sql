-- V171: explicit DBA migration only after backup/restore verification.
-- Do not alter or replace V1 rollups or any physical archive.
CREATE TABLE IF NOT EXISTS rakurs.rakurs_site_daily_rollups_v2 (
    local_day DATE NOT NULL,
    snapshot_utc DATETIME(6) NOT NULL,
    window_start_utc DATETIME(6) NOT NULL,
    window_end_utc DATETIME(6) NOT NULL,
    source_signature CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    report_json JSON NOT NULL,
    PRIMARY KEY (local_day),
    CONSTRAINT chk_site_v2_window CHECK (window_start_utc < window_end_utc AND window_end_utc <= snapshot_utc),
    CONSTRAINT chk_site_v2_signature CHECK (CHAR_LENGTH(source_signature)=64)
) ENGINE=InnoDB;
-- No automatic grant statements. Review actual account hosts before granting:
-- existing rakurs_rollup_writer: SELECT, INSERT, UPDATE on this table only;
-- existing rakurs_web: SELECT on this table and replay provenance table;
-- existing rakurs_rollup_reader: retain only existing SELECT grants.
-- A replay not recorded in rakurs_historical_replay_evidence requires explicit
-- rebuilding of affected calendar days (including 120-second brackets).
