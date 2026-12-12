-- Explicit DBA migration. Raw archive and V1/V2 rollups unchanged.
CREATE TABLE IF NOT EXISTS rakurs.rakurs_mppt_daily_rollups_v1 (
    local_day DATE NOT NULL,
    snapshot_utc DATETIME(6) NOT NULL,
    window_start_utc DATETIME(6) NOT NULL,
    window_end_utc DATETIME(6) NOT NULL,
    source_signature CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    report_json JSON NOT NULL,
    PRIMARY KEY(local_day),
    CONSTRAINT chk_mppt_v1_window CHECK(window_start_utc < window_end_utc AND window_end_utc <= snapshot_utc)
) ENGINE=InnoDB;
-- DBA: SELECT, INSERT, UPDATE on this table only to the existing rollup writer.
-- DBA: SELECT on this table only to the existing Web reader.
-- No new grants on physical archive tables.
