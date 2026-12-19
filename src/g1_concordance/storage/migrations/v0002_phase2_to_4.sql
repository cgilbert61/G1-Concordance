-- G1 Concordance Embedded Graph Schema v0002 (Phases 2-4)
-- Forward-only additive migration: behavior windows, incremental fingerprints,
-- in-DB profiling sketches, and per-estate scorer weight history.

CREATE TABLE IF NOT EXISTS behavior_windows (
    run_id VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    window_start VARCHAR,
    window_end VARCHAR,
    retention_days DOUBLE NOT NULL DEFAULT 0.0,
    query_count INTEGER NOT NULL DEFAULT 0,
    source_kind VARCHAR NOT NULL DEFAULT 'query_history',
    PRIMARY KEY (run_id, system_id, source_kind)
);

CREATE TABLE IF NOT EXISTS system_fingerprints (
    project_id VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    catalog_fingerprint VARCHAR NOT NULL,
    run_id VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (project_id, system_id)
);

CREATE TABLE IF NOT EXISTS profile_sketches (
    run_id VARCHAR NOT NULL,
    field_urn VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    distinct_count BIGINT NOT NULL DEFAULT 0,
    null_count BIGINT NOT NULL DEFAULT 0,
    row_count BIGINT NOT NULL DEFAULT 0,
    minhash_json VARCHAR NOT NULL DEFAULT '[]',
    computed_at VARCHAR NOT NULL,
    PRIMARY KEY (run_id, field_urn)
);

CREATE TABLE IF NOT EXISTS scorer_weights (
    project_id VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    weights_json VARCHAR NOT NULL,
    actor VARCHAR NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 0,
    precision_val DOUBLE,
    recall_val DOUBLE,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (project_id, version)
);
