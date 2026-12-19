"""Phase 1 Scale Acceptance Benchmark: 50,000 tables / 2,000,000 columns in No-AI mode.

Usage:
    python benchmarks/scale_benchmark.py --tables 50000 --columns 2000000 --no-ai
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from g1_concordance.matching.columnar_scale import run_columnar_scale_pipeline
from g1_concordance.storage import DuckDBGraphStore


def run_benchmark(tables: int = 50_000, columns: int = 2_000_000, output_json: Path | None = None) -> dict[str, object]:
    cols_per_table = max(1, columns // tables)
    total_cols = tables * cols_per_table
    run_id = "scale_bench_no_ai"

    with tempfile.TemporaryDirectory(prefix="g1c_scale_") as tmpdir:
        db_path = Path(tmpdir) / "scale.duckdb"
        store = DuckDBGraphStore(db_path)
        try:
            t_ingest_start = time.perf_counter()
            # Generate 50,000 tables across 5 declared production systems directly inside DuckDB
            store.conn.execute(
                f"""
                INSERT INTO datasets (
                    run_id, dataset_urn, system_id, logical_system, environment,
                    schema_name, table_name, object_type, comment, view_sql, owner, column_count
                )
                SELECT
                    '{run_id}',
                    'urn:g1c:dataset:sys_' || (i % 5) || ':core.entity_' || (i // 5),
                    'sys_' || (i % 5),
                    'logical_' || (i % 5),
                    'production',
                    'core',
                    'entity_' || (i // 5),
                    'TABLE',
                    NULL,
                    NULL,
                    'Team_' || (i % 5),
                    {cols_per_table}
                FROM range(0, {tables}) t(i)
                """
            )
            # Generate 2,000,000 columns (mix of boilerplate + business columns with planted length/type conflicts)
            store.conn.execute(
                f"""
                INSERT INTO fields (
                    run_id, field_urn, dataset_urn, system_id, schema_name, table_name,
                    column_name, ordinal_position, raw_type, canonical_type, max_length,
                    numeric_precision, numeric_scale, nullable, is_primary_key,
                    is_foreign_key, is_unique, is_boilerplate, default_expr, comment, enum_values_json
                )
                SELECT
                    '{run_id}',
                    'urn:g1c:field:sys_' || (t.i % 5) || ':core.entity_' || (t.i // 5) || '.' ||
                        CASE c.j
                            WHEN 0 THEN 'id'
                            WHEN 1 THEN 'created_at'
                            WHEN 2 THEN 'updated_at'
                            ELSE 'attr_' || c.j
                        END,
                    'urn:g1c:dataset:sys_' || (t.i % 5) || ':core.entity_' || (t.i // 5),
                    'sys_' || (t.i % 5),
                    'core',
                    'entity_' || (t.i // 5),
                    CASE c.j
                        WHEN 0 THEN 'id'
                        WHEN 1 THEN 'created_at'
                        WHEN 2 THEN 'updated_at'
                        ELSE 'attr_' || c.j
                    END,
                    c.j + 1,
                    CASE WHEN c.j = 0 THEN 'bigint'
                         WHEN c.j IN (1, 2) THEN 'timestamptz'
                         WHEN (t.i % 5) = 0 AND c.j = 3 THEN 'varchar(120)'
                         ELSE 'varchar(255)' END,
                    CASE WHEN c.j = 0 THEN 'INTEGER'
                         WHEN c.j IN (1, 2) THEN 'TIMESTAMP'
                         ELSE 'STRING' END,
                    CASE WHEN c.j = 3 AND (t.i % 5) = 0 THEN 120
                         WHEN c.j >= 3 THEN 255
                         ELSE NULL END,
                    NULL,
                    NULL,
                    CASE WHEN c.j = 0 THEN FALSE ELSE TRUE END,
                    CASE WHEN c.j = 0 THEN TRUE ELSE FALSE END,
                    FALSE,
                    CASE WHEN c.j = 0 THEN TRUE ELSE FALSE END,
                    CASE WHEN c.j IN (0, 1, 2) THEN TRUE ELSE FALSE END,
                    NULL,
                    NULL,
                    '[]'
                FROM range(0, {tables}) t(i)
                CROSS JOIN range(0, {cols_per_table}) c(j)
                """
            )
            ingest_sec = round(time.perf_counter() - t_ingest_start, 3)

            metrics = run_columnar_scale_pipeline(store.conn, run_id)
            report = asdict(metrics)
            report["ingest_seconds"] = ingest_sec
            report["end_to_end_seconds"] = round(ingest_sec + metrics.total_seconds, 3)
            report["mode"] = "No-AI (Deterministic)"
            report["target_tables"] = tables
            report["target_columns"] = total_cols
            report["columns_per_second"] = round(total_cols / max(0.001, report["end_to_end_seconds"]), 1)

            if output_json:
                output_json.parent.mkdir(parents=True, exist_ok=True)
                output_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            return report
        finally:
            store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="G1 Concordance 50k-table / 2M-column No-AI Scale Benchmark")
    parser.add_argument("--tables", type=int, default=50_000)
    parser.add_argument("--columns", type=int, default=2_000_000)
    parser.add_argument("--no-ai", action="store_true", default=True)
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args()

    result = run_benchmark(tables=args.tables, columns=args.columns, output_json=args.output_json)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
