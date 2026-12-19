"""Vectorized DuckDB columnar matching & conflict pipeline for large estates (50k+ tables / 2M+ cols).

Runs directly inside DuckDB in No-AI deterministic mode without hydrating
millions of Python objects into memory, while preserving the same two-tier
model, boilerplate exclusion, conservative cohesion floor, and mechanical
conflict detection.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import duckdb


@dataclass(frozen=True)
class ColumnarScaleMetrics:
    tables_ingested: int
    columns_ingested: int
    boilerplate_columns: int
    business_columns: int
    entity_candidate_pairs: int
    entity_concepts: int
    attribute_candidate_pairs: int
    attribute_concepts: int
    conflicts_detected: int
    ingest_seconds: float
    normalize_seconds: float
    match_cluster_seconds: float
    conflict_seconds: float
    total_seconds: float


def run_columnar_scale_pipeline(
    conn: duckdb.DuckDBPyConnection,
    run_id: str,
    *,
    entity_threshold: float = 0.72,
    attribute_threshold: float = 0.78,
    max_block_size: int = 100,
) -> ColumnarScaleMetrics:
    """Execute normalization, blocking, scoring, cohesion clustering, and conflict detection in DuckDB."""
    t0 = time.perf_counter()

    # 1. Normalization & Boilerplate classification in SQL
    conn.execute(
        """
        CREATE OR REPLACE TEMP TABLE norm_datasets AS
        SELECT
            dataset_urn,
            system_id,
            schema_name,
            table_name,
            lower(regexp_replace(table_name, 's$', '')) AS norm_table,
            split_part(lower(table_name), '_', 1) AS block_tok
        FROM datasets
        WHERE run_id = ?
        """,
        [run_id],
    )
    conn.execute(
        """
        CREATE OR REPLACE TEMP TABLE norm_fields AS
        SELECT
            field_urn,
            dataset_urn,
            system_id,
            schema_name,
            table_name,
            column_name,
            canonical_type,
            max_length,
            nullable,
            is_primary_key,
            is_unique,
            lower(column_name) IN (
                'id', 'created_at', 'updated_at', 'deleted_at',
                'created_by', 'updated_by', 'is_active', 'version', 'status', 'flag'
            ) AS is_bp,
            lower(column_name) AS norm_col
        FROM fields
        WHERE run_id = ?
        """,
        [run_id],
    )
    t_norm = time.perf_counter()

    # 2. Tier-1 Entity blocking & scoring (bounded block sizes to avoid O(N^2))
    conn.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE entity_block_sizes AS
        SELECT block_tok, COUNT(*) AS cnt
        FROM norm_datasets
        WHERE length(block_tok) >= 2
        GROUP BY block_tok
        HAVING COUNT(*) BETWEEN 2 AND {int(max_block_size)}
        """
    )
    conn.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE entity_pairs AS
        SELECT
            a.dataset_urn AS urn_a,
            b.dataset_urn AS urn_b,
            a.norm_table AS name_a,
            b.norm_table AS name_b,
            jaro_winkler_similarity(a.norm_table, b.norm_table) AS score
        FROM norm_datasets a
        JOIN entity_block_sizes bs ON bs.block_tok = a.block_tok
        JOIN norm_datasets b
          ON b.block_tok = a.block_tok
         AND a.dataset_urn < b.dataset_urn
         AND (a.system_id != b.system_id OR a.schema_name != b.schema_name)
        WHERE jaro_winkler_similarity(a.norm_table, b.norm_table) >= {float(entity_threshold)}
        """
    )

    # Cohesion-disciplined entity grouping: exact normalized canonical key within matched pairs
    conn.execute(
        """
        CREATE OR REPLACE TEMP TABLE entity_clusters AS
        SELECT
            norm_table AS concept_key,
            COUNT(DISTINCT dataset_urn) AS member_count,
            MIN(dataset_urn) AS concept_anchor
        FROM (
            SELECT a.dataset_urn, a.norm_table FROM norm_datasets a
            WHERE a.dataset_urn IN (SELECT urn_a FROM entity_pairs UNION SELECT urn_b FROM entity_pairs)
        )
        GROUP BY norm_table
        HAVING COUNT(DISTINCT dataset_urn) >= 2
        """
    )

    # 3. Tier-2 Attribute blocking & scoring on non-boilerplate columns (scoped to entity concept)
    conn.execute(
        """
        CREATE OR REPLACE TEMP TABLE scoped_business_fields AS
        SELECT
            f.field_urn,
            f.dataset_urn,
            f.system_id,
            f.column_name,
            f.norm_col,
            f.canonical_type,
            f.max_length,
            f.nullable,
            f.is_primary_key,
            f.is_unique,
            d.norm_table AS entity_key
        FROM norm_fields f
        JOIN norm_datasets d ON d.dataset_urn = f.dataset_urn
        WHERE NOT f.is_bp
        """
    )
    conn.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE attr_block_sizes AS
        SELECT entity_key, norm_col, COUNT(*) AS cnt
        FROM scoped_business_fields
        GROUP BY entity_key, norm_col
        HAVING COUNT(*) BETWEEN 2 AND {int(max_block_size)}
        """
    )
    conn.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE attr_pairs AS
        SELECT
            a.field_urn AS urn_a,
            b.field_urn AS urn_b,
            a.entity_key,
            a.norm_col,
            CASE
                WHEN a.canonical_type = b.canonical_type THEN 1.0
                ELSE 0.78
            END AS score
        FROM scoped_business_fields a
        JOIN attr_block_sizes bs
          ON bs.entity_key = a.entity_key AND bs.norm_col = a.norm_col
        JOIN scoped_business_fields b
          ON b.entity_key = a.entity_key
         AND b.norm_col = a.norm_col
         AND a.field_urn < b.field_urn
         AND a.dataset_urn != b.dataset_urn
        WHERE (CASE WHEN a.canonical_type = b.canonical_type THEN 1.0 ELSE 0.78 END) >= {float(attribute_threshold)}
        """
    )
    t_match = time.perf_counter()

    # 4. Mechanical conflict detection per cohesive attribute cluster
    conn.execute(
        """
        CREATE OR REPLACE TEMP TABLE scale_conflicts AS
        SELECT
            entity_key,
            norm_col,
            COUNT(DISTINCT canonical_type) AS distinct_types,
            COUNT(DISTINCT max_length) AS distinct_lengths,
            COUNT(DISTINCT nullable) AS distinct_nullability,
            COUNT(DISTINCT (is_primary_key OR is_unique)) AS distinct_uniqueness
        FROM scoped_business_fields
        WHERE (entity_key, norm_col) IN (SELECT entity_key, norm_col FROM attr_block_sizes)
        GROUP BY entity_key, norm_col
        HAVING COUNT(DISTINCT canonical_type) > 1
            OR COUNT(DISTINCT max_length) > 1
            OR COUNT(DISTINCT nullable) > 1
            OR COUNT(DISTINCT (is_primary_key OR is_unique)) > 1
        """
    )
    t_conf = time.perf_counter()

    tables_cnt = int(conn.execute("SELECT COUNT(*) FROM norm_datasets").fetchone()[0])
    cols_cnt = int(conn.execute("SELECT COUNT(*) FROM norm_fields").fetchone()[0])
    bp_cnt = int(conn.execute("SELECT COUNT(*) FROM norm_fields WHERE is_bp").fetchone()[0])
    ent_pairs = int(conn.execute("SELECT COUNT(*) FROM entity_pairs").fetchone()[0])
    ent_clusters = int(conn.execute("SELECT COUNT(*) FROM entity_clusters").fetchone()[0])
    attr_pairs = int(conn.execute("SELECT COUNT(*) FROM attr_pairs").fetchone()[0])
    attr_clusters = int(conn.execute("SELECT COUNT(*) FROM attr_block_sizes").fetchone()[0])
    cfl_cnt = int(conn.execute("SELECT COUNT(*) FROM scale_conflicts").fetchone()[0])

    return ColumnarScaleMetrics(
        tables_ingested=tables_cnt,
        columns_ingested=cols_cnt,
        boilerplate_columns=bp_cnt,
        business_columns=cols_cnt - bp_cnt,
        entity_candidate_pairs=ent_pairs,
        entity_concepts=ent_clusters,
        attribute_candidate_pairs=attr_pairs,
        attribute_concepts=attr_clusters,
        conflicts_detected=cfl_cnt,
        ingest_seconds=0.0,
        normalize_seconds=round(t_norm - t0, 3),
        match_cluster_seconds=round(t_match - t_norm, 3),
        conflict_seconds=round(t_conf - t_match, 3),
        total_seconds=round(t_conf - t0, 3),
    )
