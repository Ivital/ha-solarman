-- RAKURS V141: separate provenance for retrospective identity admission.
-- Apply with an authorized DBA. No changes to existing tables or data.
CREATE TABLE IF NOT EXISTS rakurs_historical_replay_evidence (
    frame_id BIGINT UNSIGNED NOT NULL,
    field_id BIGINT UNSIGNED NOT NULL,
    device_id BIGINT UNSIGNED NOT NULL,
    poll_id BIGINT UNSIGNED NOT NULL,
    observed_at_utc DATETIME(6) NOT NULL,
    mapping_revision CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    policy VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    proof_json JSON NOT NULL,
    replayed_at_utc DATETIME(6) NOT NULL,
    PRIMARY KEY (frame_id, field_id),
    KEY ix_historical_replay_device_time (device_id, observed_at_utc)
) ENGINE=InnoDB;
