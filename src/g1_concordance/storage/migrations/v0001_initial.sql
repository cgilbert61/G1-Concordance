-- G1 Concordance Embedded Graph Schema v0001
-- DataHub / OpenMetadata-aligned dataset, field, lineage, concept, conflict, and governance tables.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name VARCHAR NOT NULL,
    checksum VARCHAR NOT NULL,
    applied_at VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    project_id VARCHAR PRIMARY KEY,
    name VARCHAR NOT NULL,
    environment_class VARCHAR NOT NULL DEFAULT 'production',
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR PRIMARY KEY,
    project_id VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    stage VARCHAR NOT NULL DEFAULT 'init',
    scanner_version VARCHAR NOT NULL,
    config_hash VARCHAR NOT NULL,
    estate_snapshot_id VARCHAR NOT NULL,
    ai_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ai_provider VARCHAR,
    ai_model VARCHAR,
    ai_version VARCHAR,
    started_at VARCHAR NOT NULL,
    completed_at VARCHAR,
    error VARCHAR
);

CREATE TABLE IF NOT EXISTS systems (
    system_urn VARCHAR PRIMARY KEY,
    run_id VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    logical_system VARCHAR NOT NULL,
    environment VARCHAR NOT NULL,
    dialect VARCHAR NOT NULL,
    in_scope_schemas_json VARCHAR NOT NULL,
    owner VARCHAR,
    ro_override_by VARCHAR
);

CREATE TABLE IF NOT EXISTS datasets (
    run_id VARCHAR NOT NULL,
    dataset_urn VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    logical_system VARCHAR NOT NULL,
    environment VARCHAR NOT NULL,
    schema_name VARCHAR NOT NULL,
    table_name VARCHAR NOT NULL,
    object_type VARCHAR NOT NULL DEFAULT 'TABLE',
    comment VARCHAR,
    view_sql VARCHAR,
    owner VARCHAR,
    column_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, dataset_urn)
);

CREATE TABLE IF NOT EXISTS fields (
    run_id VARCHAR NOT NULL,
    field_urn VARCHAR NOT NULL,
    dataset_urn VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    schema_name VARCHAR NOT NULL,
    table_name VARCHAR NOT NULL,
    column_name VARCHAR NOT NULL,
    ordinal_position INTEGER NOT NULL DEFAULT 1,
    raw_type VARCHAR NOT NULL,
    canonical_type VARCHAR NOT NULL,
    max_length INTEGER,
    numeric_precision INTEGER,
    numeric_scale INTEGER,
    nullable BOOLEAN NOT NULL DEFAULT TRUE,
    is_primary_key BOOLEAN NOT NULL DEFAULT FALSE,
    is_foreign_key BOOLEAN NOT NULL DEFAULT FALSE,
    is_unique BOOLEAN NOT NULL DEFAULT FALSE,
    is_boilerplate BOOLEAN NOT NULL DEFAULT FALSE,
    default_expr VARCHAR,
    comment VARCHAR,
    enum_values_json VARCHAR NOT NULL DEFAULT '[]',
    PRIMARY KEY (run_id, field_urn)
);

CREATE TABLE IF NOT EXISTS constraints (
    run_id VARCHAR NOT NULL,
    constraint_urn VARCHAR NOT NULL,
    dataset_urn VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    constraint_name VARCHAR NOT NULL,
    constraint_type VARCHAR NOT NULL,
    columns_json VARCHAR NOT NULL,
    ref_dataset_urn VARCHAR,
    ref_columns_json VARCHAR NOT NULL DEFAULT '[]',
    check_clause VARCHAR,
    PRIMARY KEY (run_id, constraint_urn)
);

CREATE TABLE IF NOT EXISTS codesets (
    run_id VARCHAR NOT NULL,
    codeset_urn VARCHAR NOT NULL,
    field_urn VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    values_json VARCHAR NOT NULL,
    source_kind VARCHAR NOT NULL DEFAULT 'ENUM',
    PRIMARY KEY (run_id, codeset_urn)
);

CREATE TABLE IF NOT EXISTS lineage_edges (
    run_id VARCHAR NOT NULL,
    edge_urn VARCHAR NOT NULL,
    source_urn VARCHAR NOT NULL,
    target_urn VARCHAR NOT NULL,
    edge_type VARCHAR NOT NULL,
    weight DOUBLE NOT NULL DEFAULT 1.0,
    metadata_json VARCHAR NOT NULL DEFAULT '{}',
    PRIMARY KEY (run_id, edge_urn)
);

CREATE TABLE IF NOT EXISTS pair_scores (
    run_id VARCHAR NOT NULL,
    urn_a VARCHAR NOT NULL,
    urn_b VARCHAR NOT NULL,
    tier VARCHAR NOT NULL,
    score DOUBLE NOT NULL,
    reduced_signal BOOLEAN NOT NULL DEFAULT TRUE,
    evidence_json VARCHAR NOT NULL,
    PRIMARY KEY (run_id, urn_a, urn_b)
);

CREATE TABLE IF NOT EXISTS concepts (
    run_id VARCHAR NOT NULL,
    concept_urn VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    tier VARCHAR NOT NULL,
    parent_entity_urn VARCHAR,
    min_pairwise_score DOUBLE NOT NULL,
    avg_pairwise_score DOUBLE NOT NULL,
    member_count INTEGER NOT NULL,
    reduced_signal BOOLEAN NOT NULL DEFAULT TRUE,
    is_boilerplate BOOLEAN NOT NULL DEFAULT FALSE,
    definition VARCHAR,
    definition_ai_generated BOOLEAN NOT NULL DEFAULT FALSE,
    definition_ai_provider VARCHAR,
    definition_ai_model VARCHAR,
    PRIMARY KEY (run_id, concept_urn)
);

CREATE TABLE IF NOT EXISTS concept_members (
    run_id VARCHAR NOT NULL,
    concept_urn VARCHAR NOT NULL,
    member_urn VARCHAR NOT NULL,
    tier VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    schema_name VARCHAR NOT NULL,
    table_name VARCHAR NOT NULL,
    column_name VARCHAR,
    canonical_type VARCHAR,
    cohesion_score DOUBLE NOT NULL DEFAULT 1.0,
    is_boilerplate BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (run_id, concept_urn, member_urn)
);

CREATE TABLE IF NOT EXISTS conflicts (
    run_id VARCHAR NOT NULL,
    conflict_id VARCHAR NOT NULL,
    concept_urn VARCHAR NOT NULL,
    concept_name VARCHAR NOT NULL,
    tier VARCHAR NOT NULL,
    conflict_type VARCHAR NOT NULL,
    blast_radius INTEGER NOT NULL DEFAULT 0,
    owner VARCHAR,
    evidence_hash VARCHAR NOT NULL,
    member_pairs_json VARCHAR NOT NULL,
    definitions_json VARCHAR NOT NULL,
    question VARCHAR NOT NULL,
    question_ai_generated BOOLEAN NOT NULL DEFAULT FALSE,
    question_ai_provider VARCHAR,
    question_ai_model VARCHAR,
    PRIMARY KEY (run_id, conflict_id)
);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id VARCHAR PRIMARY KEY,
    urn_a VARCHAR NOT NULL,
    urn_b VARCHAR NOT NULL,
    verdict VARCHAR NOT NULL,
    evidence_hash VARCHAR NOT NULL,
    decider_name VARCHAR NOT NULL,
    rationale VARCHAR NOT NULL DEFAULT '',
    decided_at VARCHAR NOT NULL,
    reopened BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS coverage_entries (
    run_id VARCHAR NOT NULL,
    system_id VARCHAR NOT NULL,
    logical_system VARCHAR NOT NULL,
    environment VARCHAR NOT NULL,
    state VARCHAR NOT NULL,
    in_scope_schemas_json VARCHAR NOT NULL,
    read_only_verified BOOLEAN,
    read_only_override_by VARCHAR,
    error VARCHAR,
    tables_extracted INTEGER NOT NULL DEFAULT 0,
    columns_extracted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, system_id)
);

CREATE TABLE IF NOT EXISTS sanitization_events (
    run_id VARCHAR NOT NULL,
    object_urn VARCHAR NOT NULL,
    field_name VARCHAR NOT NULL,
    rule_id VARCHAR NOT NULL,
    redaction_count INTEGER NOT NULL DEFAULT 1,
    timestamp VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_audit_log (
    run_id VARCHAR NOT NULL,
    job_type VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    payload_json VARCHAR NOT NULL,
    redactions_applied INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd DOUBLE NOT NULL DEFAULT 0.0,
    cached BOOLEAN NOT NULL DEFAULT FALSE,
    timestamp VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_cache (
    cache_key VARCHAR PRIMARY KEY,
    job_type VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    response_json VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS activity_log (
    event_id VARCHAR PRIMARY KEY,
    project_id VARCHAR NOT NULL,
    action VARCHAR NOT NULL,
    actor VARCHAR NOT NULL,
    details_json VARCHAR NOT NULL,
    timestamp VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS signing_keys (
    fingerprint VARCHAR PRIMARY KEY,
    public_key_pem VARCHAR NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at VARCHAR NOT NULL,
    rotated_at VARCHAR
);
