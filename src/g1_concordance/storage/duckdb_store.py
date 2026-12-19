"""Embedded DuckDB GraphStore implementation with versioned transactional migrations."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import duckdb

from g1_concordance.models import (
    ActivityLogEntry,
    AIAuditEntry,
    BehaviorEvidenceWindow,
    CanonicalType,
    CodeSetRecord,
    ConceptMember,
    ConceptRecord,
    ConceptTier,
    ConflictRecord,
    ConstraintRecord,
    CoverageState,
    DatasetRecord,
    DecisionRecord,
    DecisionVerdict,
    FieldRecord,
    LineageEdge,
    PairScore,
    ProfileSketchRecord,
    RunProvenance,
    RunStatus,
    SanitizationEvent,
    SystemCoverageEntry,
    utc_now_iso,
)
from g1_concordance.storage.base import GraphStore

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


class DuckDBGraphStore(GraphStore):
    """Project-scoped embedded DuckDB graph store."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path) if str(db_path) != ":memory:" else db_path
        if isinstance(self.db_path, Path):
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(self.db_path))
        self._apply_migrations()

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _sql_literal(val: Any) -> str:
        if val is None:
            return "NULL"
        if isinstance(val, bool):
            return "TRUE" if val else "FALSE"
        if isinstance(val, (int, float)):
            return str(val)
        escaped = str(val).replace("'", "''")
        return f"'{escaped}'"

    def _bulk_insert(self, sql: str, rows: list[tuple[Any, ...]]) -> None:
        """Fast multi-row VALUES insert avoiding DuckDB per-parameter Python module probes."""
        if not rows:
            return
        prefix, _, _ = sql.partition("VALUES")
        if not prefix:
            for row in rows:
                self.conn.execute(sql, list(row))
            return
        chunk_size = 200
        for i in range(0, len(rows), chunk_size):
            chunk = rows[i : i + chunk_size]
            value_groups = [
                "(" + ", ".join(self._sql_literal(v) for v in row) + ")" for row in chunk
            ]
            multi_sql = f"{prefix}VALUES " + ", ".join(value_groups)
            self.conn.execute(multi_sql)

    def _apply_migrations(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name VARCHAR NOT NULL,
                checksum VARCHAR NOT NULL,
                applied_at VARCHAR NOT NULL
            )
            """
        )
        applied = {
            row[0]: row[1]
            for row in self.conn.execute("SELECT version, checksum FROM schema_migrations").fetchall()
        }
        migration_files = sorted(MIGRATIONS_DIR.glob("v*.sql"))
        for sql_file in migration_files:
            stem = sql_file.stem  # e.g. v0001_initial
            version_str, _, name = stem.partition("_")
            version = int(version_str.lstrip("v"))
            sql_text = sql_file.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql_text.encode("utf-8")).hexdigest()
            if version in applied:
                if applied[version] != checksum:
                    raise RuntimeError(
                        f"Migration checksum mismatch for v{version:04d} ({sql_file.name})"
                    )
                continue
            self.conn.execute("BEGIN TRANSACTION")
            try:
                self.conn.execute(sql_text)
                self.conn.execute(
                    "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
                    "VALUES (?, ?, ?, ?)",
                    [version, name or stem, checksum, utc_now_iso()],
                )
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def schema_version(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
        return int(row[0]) if row else 0

    def ensure_project(self, project_id: str, name: str, environment_class: str) -> None:
        now = utc_now_iso()
        existing = self.conn.execute(
            "SELECT project_id FROM projects WHERE project_id = ?", [project_id]
        ).fetchone()
        if existing:
            self.conn.execute(
                "UPDATE projects SET name = ?, environment_class = ?, updated_at = ? "
                "WHERE project_id = ?",
                [name, environment_class, now, project_id],
            )
        else:
            self.conn.execute(
                "INSERT INTO projects (project_id, name, environment_class, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [project_id, name, environment_class, now, now],
            )

    def create_run(self, project_id: str, provenance: RunProvenance) -> None:
        self.conn.execute(
            """
            INSERT INTO runs (
                run_id, project_id, status, stage, scanner_version, config_hash,
                estate_snapshot_id, ai_enabled, ai_provider, ai_model, ai_version, started_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                provenance.run_id,
                project_id,
                RunStatus.RUNNING.value,
                "discovery",
                provenance.scanner_version,
                provenance.config_hash,
                provenance.estate_snapshot_id,
                provenance.ai_enabled,
                provenance.ai_provider,
                provenance.ai_model,
                provenance.ai_version,
                utc_now_iso(),
            ],
        )

    def update_run_status(
        self,
        run_id: str,
        status: RunStatus,
        stage: str,
        error: str | None = None,
    ) -> None:
        completed_at = (
            utc_now_iso()
            if status in {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
            else None
        )
        self.conn.execute(
            """
            UPDATE runs
            SET status = ?, stage = ?, error = COALESCE(?, error),
                completed_at = COALESCE(?, completed_at)
            WHERE run_id = ?
            """,
            [status.value, stage, error, completed_at, run_id],
        )

    def list_runs(self, project_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT run_id, project_id, status, stage, scanner_version, config_hash,
                   estate_snapshot_id, ai_enabled, ai_provider, ai_model, ai_version,
                   started_at, completed_at, error
            FROM runs WHERE project_id = ?
            ORDER BY started_at DESC
            """,
            [project_id],
        ).fetchall()
        cols = [
            "run_id",
            "project_id",
            "status",
            "stage",
            "scanner_version",
            "config_hash",
            "estate_snapshot_id",
            "ai_enabled",
            "ai_provider",
            "ai_model",
            "ai_version",
            "started_at",
            "completed_at",
            "error",
        ]
        return [dict(zip(cols, r, strict=True)) for r in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT run_id, project_id, status, stage, scanner_version, config_hash,
                   estate_snapshot_id, ai_enabled, ai_provider, ai_model, ai_version,
                   started_at, completed_at, error
            FROM runs WHERE run_id = ?
            """,
            [run_id],
        ).fetchone()
        if not row:
            return None
        cols = [
            "run_id",
            "project_id",
            "status",
            "stage",
            "scanner_version",
            "config_hash",
            "estate_snapshot_id",
            "ai_enabled",
            "ai_provider",
            "ai_model",
            "ai_version",
            "started_at",
            "completed_at",
            "error",
        ]
        return dict(zip(cols, row, strict=True))

    def insert_datasets(self, run_id: str, datasets: list[DatasetRecord]) -> None:
        if not datasets:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO datasets (
                run_id, dataset_urn, system_id, logical_system, environment,
                schema_name, table_name, object_type, comment, view_sql, owner, column_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    d.dataset_urn,
                    d.system_id,
                    d.logical_system,
                    d.environment,
                    d.schema_name,
                    d.table_name,
                    d.object_type,
                    d.comment,
                    d.view_sql,
                    d.owner,
                    d.column_count,
                )
                for d in datasets
            ],
        )

    def insert_fields(self, run_id: str, fields: list[FieldRecord]) -> None:
        if not fields:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO fields (
                run_id, field_urn, dataset_urn, system_id, schema_name, table_name,
                column_name, ordinal_position, raw_type, canonical_type, max_length,
                numeric_precision, numeric_scale, nullable, is_primary_key,
                is_foreign_key, is_unique, is_boilerplate, default_expr, comment,
                enum_values_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    f.field_urn,
                    f.dataset_urn,
                    f.system_id,
                    f.schema_name,
                    f.table_name,
                    f.column_name,
                    f.ordinal_position,
                    f.raw_type,
                    f.canonical_type.value,
                    f.max_length,
                    f.numeric_precision,
                    f.numeric_scale,
                    f.nullable,
                    f.is_primary_key,
                    f.is_foreign_key,
                    f.is_unique,
                    f.is_boilerplate,
                    f.default_expr,
                    f.comment,
                    json.dumps(f.enum_values),
                )
                for f in fields
            ],
        )

    def insert_constraints(self, run_id: str, constraints: list[ConstraintRecord]) -> None:
        if not constraints:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO constraints (
                run_id, constraint_urn, dataset_urn, system_id, constraint_name,
                constraint_type, columns_json, ref_dataset_urn, ref_columns_json, check_clause
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    c.constraint_urn,
                    c.dataset_urn,
                    c.system_id,
                    c.constraint_name,
                    c.constraint_type,
                    json.dumps(c.columns),
                    c.ref_dataset_urn,
                    json.dumps(c.ref_columns),
                    c.check_clause,
                )
                for c in constraints
            ],
        )

    def insert_codesets(self, run_id: str, codesets: list[CodeSetRecord]) -> None:
        if not codesets:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO codesets (
                run_id, codeset_urn, field_urn, system_id, name, values_json, source_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    cs.codeset_urn,
                    cs.field_urn,
                    cs.system_id,
                    cs.name,
                    json.dumps(cs.values),
                    cs.source_kind,
                )
                for cs in codesets
            ],
        )

    def insert_lineage_edges(self, run_id: str, edges: list[LineageEdge]) -> None:
        if not edges:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO lineage_edges (
                run_id, edge_urn, source_urn, target_urn, edge_type, weight, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    e.edge_urn,
                    e.source_urn,
                    e.target_urn,
                    e.edge_type,
                    e.weight,
                    json.dumps(e.metadata, sort_keys=True),
                )
                for e in edges
            ],
        )

    def get_datasets(self, run_id: str) -> list[DatasetRecord]:
        rows = self.conn.execute(
            """
            SELECT dataset_urn, system_id, logical_system, environment, schema_name,
                   table_name, object_type, comment, view_sql, owner, column_count
            FROM datasets WHERE run_id = ? ORDER BY dataset_urn
            """,
            [run_id],
        ).fetchall()
        return [
            DatasetRecord(
                dataset_urn=r[0],
                system_id=r[1],
                logical_system=r[2],
                environment=r[3],
                schema_name=r[4],
                table_name=r[5],
                object_type=r[6],
                comment=r[7],
                view_sql=r[8],
                owner=r[9],
                column_count=r[10],
            )
            for r in rows
        ]

    def get_fields(self, run_id: str) -> list[FieldRecord]:
        rows = self.conn.execute(
            """
            SELECT field_urn, dataset_urn, system_id, schema_name, table_name,
                   column_name, ordinal_position, raw_type, canonical_type, max_length,
                   numeric_precision, numeric_scale, nullable, is_primary_key,
                   is_foreign_key, is_unique, is_boilerplate, default_expr, comment,
                   enum_values_json
            FROM fields WHERE run_id = ? ORDER BY field_urn
            """,
            [run_id],
        ).fetchall()
        return [
            FieldRecord(
                field_urn=r[0],
                dataset_urn=r[1],
                system_id=r[2],
                schema_name=r[3],
                table_name=r[4],
                column_name=r[5],
                ordinal_position=r[6],
                raw_type=r[7],
                canonical_type=CanonicalType(r[8]),
                max_length=r[9],
                numeric_precision=r[10],
                numeric_scale=r[11],
                nullable=r[12],
                is_primary_key=r[13],
                is_foreign_key=r[14],
                is_unique=r[15],
                is_boilerplate=r[16],
                default_expr=r[17],
                comment=r[18],
                enum_values=json.loads(r[19]),
            )
            for r in rows
        ]

    def get_constraints(self, run_id: str) -> list[ConstraintRecord]:
        rows = self.conn.execute(
            """
            SELECT constraint_urn, dataset_urn, system_id, constraint_name, constraint_type,
                   columns_json, ref_dataset_urn, ref_columns_json, check_clause
            FROM constraints WHERE run_id = ? ORDER BY constraint_urn
            """,
            [run_id],
        ).fetchall()
        return [
            ConstraintRecord(
                constraint_urn=r[0],
                dataset_urn=r[1],
                system_id=r[2],
                constraint_name=r[3],
                constraint_type=r[4],
                columns=json.loads(r[5]),
                ref_dataset_urn=r[6],
                ref_columns=json.loads(r[7]),
                check_clause=r[8],
            )
            for r in rows
        ]

    def get_codesets(self, run_id: str) -> list[CodeSetRecord]:
        rows = self.conn.execute(
            """
            SELECT codeset_urn, field_urn, system_id, name, values_json, source_kind
            FROM codesets WHERE run_id = ? ORDER BY codeset_urn
            """,
            [run_id],
        ).fetchall()
        return [
            CodeSetRecord(
                codeset_urn=r[0],
                field_urn=r[1],
                system_id=r[2],
                name=r[3],
                values=json.loads(r[4]),
                source_kind=r[5],
            )
            for r in rows
        ]

    def get_lineage_edges(self, run_id: str) -> list[LineageEdge]:
        rows = self.conn.execute(
            """
            SELECT edge_urn, source_urn, target_urn, edge_type, weight, metadata_json
            FROM lineage_edges WHERE run_id = ? ORDER BY edge_urn
            """,
            [run_id],
        ).fetchall()
        return [
            LineageEdge(
                edge_urn=r[0],
                source_urn=r[1],
                target_urn=r[2],
                edge_type=r[3],
                weight=r[4],
                metadata=json.loads(r[5]),
            )
            for r in rows
        ]

    def insert_pair_scores(self, run_id: str, scores: list[PairScore]) -> None:
        if not scores:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO pair_scores (
                run_id, urn_a, urn_b, tier, score, reduced_signal, evidence_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    s.urn_a,
                    s.urn_b,
                    s.tier.value,
                    s.score,
                    s.reduced_signal,
                    s.evidence.model_dump_json(),
                )
                for s in scores
            ],
        )

    def insert_concepts(self, run_id: str, concepts: list[ConceptRecord]) -> None:
        if not concepts:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO concepts (
                run_id, concept_urn, name, tier, parent_entity_urn,
                min_pairwise_score, avg_pairwise_score, member_count,
                reduced_signal, is_boilerplate, definition,
                definition_ai_generated, definition_ai_provider, definition_ai_model
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    c.concept_urn,
                    c.name,
                    c.tier.value,
                    c.parent_entity_urn,
                    c.min_pairwise_score,
                    c.avg_pairwise_score,
                    c.member_count,
                    c.reduced_signal,
                    c.is_boilerplate,
                    c.definition,
                    c.definition_ai_generated,
                    c.definition_ai_provider,
                    c.definition_ai_model,
                )
                for c in concepts
            ],
        )
        member_rows = [
            (
                run_id,
                c.concept_urn,
                m.member_urn,
                m.tier.value,
                m.system_id,
                m.schema_name,
                m.table_name,
                m.column_name,
                m.canonical_type,
                m.cohesion_score,
                m.is_boilerplate,
            )
            for c in concepts
            for m in c.members
        ]
        if member_rows:
            self._bulk_insert(
                """
                INSERT OR REPLACE INTO concept_members (
                    run_id, concept_urn, member_urn, tier, system_id, schema_name,
                    table_name, column_name, canonical_type, cohesion_score, is_boilerplate
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                member_rows,
            )

    def get_concepts(self, run_id: str) -> list[ConceptRecord]:
        rows = self.conn.execute(
            """
            SELECT concept_urn, name, tier, parent_entity_urn, min_pairwise_score,
                   avg_pairwise_score, member_count, reduced_signal, is_boilerplate,
                   definition, definition_ai_generated, definition_ai_provider, definition_ai_model
            FROM concepts WHERE run_id = ? ORDER BY tier, concept_urn
            """,
            [run_id],
        ).fetchall()
        member_rows = self.conn.execute(
            """
            SELECT concept_urn, member_urn, tier, system_id, schema_name, table_name,
                   column_name, canonical_type, cohesion_score, is_boilerplate
            FROM concept_members WHERE run_id = ? ORDER BY concept_urn, member_urn
            """,
            [run_id],
        ).fetchall()
        members_by_concept: dict[str, list[ConceptMember]] = {}
        for m in member_rows:
            members_by_concept.setdefault(m[0], []).append(
                ConceptMember(
                    concept_urn=m[0],
                    member_urn=m[1],
                    tier=ConceptTier(m[2]),
                    system_id=m[3],
                    schema_name=m[4],
                    table_name=m[5],
                    column_name=m[6],
                    canonical_type=m[7],
                    cohesion_score=m[8],
                    is_boilerplate=m[9],
                )
            )
        return [
            ConceptRecord(
                concept_urn=r[0],
                name=r[1],
                tier=ConceptTier(r[2]),
                parent_entity_urn=r[3],
                min_pairwise_score=r[4],
                avg_pairwise_score=r[5],
                member_count=r[6],
                reduced_signal=r[7],
                is_boilerplate=r[8],
                definition=r[9],
                definition_ai_generated=r[10],
                definition_ai_provider=r[11],
                definition_ai_model=r[12],
                members=members_by_concept.get(r[0], []),
            )
            for r in rows
        ]

    def insert_conflicts(self, run_id: str, conflicts: list[ConflictRecord]) -> None:
        if not conflicts:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO conflicts (
                run_id, conflict_id, concept_urn, concept_name, tier, conflict_type,
                blast_radius, owner, evidence_hash, member_pairs_json, definitions_json,
                question, question_ai_generated, question_ai_provider, question_ai_model
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    c.conflict_id,
                    c.concept_urn,
                    c.concept_name,
                    c.tier.value,
                    c.conflict_type,
                    c.blast_radius,
                    c.owner,
                    c.evidence_hash,
                    json.dumps([list(p) for p in c.member_pairs]),
                    json.dumps(c.definitions, sort_keys=True),
                    c.question,
                    c.question_ai_generated,
                    c.question_ai_provider,
                    c.question_ai_model,
                )
                for c in conflicts
            ],
        )

    def get_conflicts(self, run_id: str) -> list[ConflictRecord]:
        rows = self.conn.execute(
            """
            SELECT conflict_id, concept_urn, concept_name, tier, conflict_type,
                   blast_radius, owner, evidence_hash, member_pairs_json,
                   definitions_json, question, question_ai_generated,
                   question_ai_provider, question_ai_model
            FROM conflicts WHERE run_id = ?
            ORDER BY blast_radius DESC, conflict_id ASC
            """,
            [run_id],
        ).fetchall()
        return [
            ConflictRecord(
                conflict_id=r[0],
                concept_urn=r[1],
                concept_name=r[2],
                tier=ConceptTier(r[3]),
                conflict_type=r[4],
                blast_radius=r[5],
                owner=r[6],
                evidence_hash=r[7],
                member_pairs=[(p[0], p[1]) for p in json.loads(r[8])],
                definitions=json.loads(r[9]),
                question=r[10],
                question_ai_generated=r[11],
                question_ai_provider=r[12],
                question_ai_model=r[13],
            )
            for r in rows
        ]

    def save_decision(self, decision: DecisionRecord) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO decisions (
                decision_id, urn_a, urn_b, verdict, evidence_hash,
                decider_name, rationale, decided_at, reopened
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                decision.decision_id,
                decision.urn_a,
                decision.urn_b,
                decision.verdict.value,
                decision.evidence_hash,
                decision.decider_name,
                decision.rationale,
                decision.decided_at,
                decision.reopened,
            ],
        )

    def list_decisions(self) -> list[DecisionRecord]:
        rows = self.conn.execute(
            """
            SELECT decision_id, urn_a, urn_b, verdict, evidence_hash,
                   decider_name, rationale, decided_at, reopened
            FROM decisions ORDER BY decided_at ASC, decision_id ASC
            """
        ).fetchall()
        return [
            DecisionRecord(
                decision_id=r[0],
                urn_a=r[1],
                urn_b=r[2],
                verdict=DecisionVerdict(r[3]),
                evidence_hash=r[4],
                decider_name=r[5],
                rationale=r[6],
                decided_at=r[7],
                reopened=r[8],
            )
            for r in rows
        ]

    def save_coverage_entries(self, run_id: str, entries: list[SystemCoverageEntry]) -> None:
        if not entries:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO coverage_entries (
                run_id, system_id, logical_system, environment, state,
                in_scope_schemas_json, read_only_verified, read_only_override_by,
                error, tables_extracted, columns_extracted
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    e.system_id,
                    e.logical_system,
                    e.environment,
                    e.state.value,
                    json.dumps(e.in_scope_schemas),
                    e.read_only_verified,
                    e.read_only_override_by,
                    e.error,
                    e.tables_extracted,
                    e.columns_extracted,
                )
                for e in entries
            ],
        )

    def get_coverage_entries(self, run_id: str) -> list[SystemCoverageEntry]:
        rows = self.conn.execute(
            """
            SELECT system_id, logical_system, environment, state, in_scope_schemas_json,
                   read_only_verified, read_only_override_by, error, tables_extracted,
                   columns_extracted
            FROM coverage_entries WHERE run_id = ? ORDER BY system_id
            """,
            [run_id],
        ).fetchall()
        return [
            SystemCoverageEntry(
                system_id=r[0],
                logical_system=r[1],
                environment=r[2],
                state=CoverageState(r[3]),
                in_scope_schemas=json.loads(r[4]),
                read_only_verified=r[5],
                read_only_override_by=r[6],
                error=r[7],
                tables_extracted=r[8],
                columns_extracted=r[9],
            )
            for r in rows
        ]

    def append_sanitization_events(self, events: list[SanitizationEvent]) -> None:
        if not events:
            return
        self._bulk_insert(
            """
            INSERT INTO sanitization_events (
                run_id, object_urn, field_name, rule_id, redaction_count, timestamp
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (e.run_id, e.object_urn, e.field_name, e.rule_id, e.redaction_count, e.timestamp)
                for e in events
            ],
        )

    def list_sanitization_events(self, run_id: str) -> list[SanitizationEvent]:
        rows = self.conn.execute(
            """
            SELECT run_id, object_urn, field_name, rule_id, redaction_count, timestamp
            FROM sanitization_events WHERE run_id = ? ORDER BY timestamp ASC
            """,
            [run_id],
        ).fetchall()
        return [
            SanitizationEvent(
                run_id=r[0],
                object_urn=r[1],
                field_name=r[2],
                rule_id=r[3],
                redaction_count=r[4],
                timestamp=r[5],
            )
            for r in rows
        ]

    def append_ai_audit(self, entry: AIAuditEntry) -> None:
        self.conn.execute(
            """
            INSERT INTO ai_audit_log (
                run_id, job_type, provider, model, payload_json, redactions_applied,
                input_tokens, output_tokens, estimated_cost_usd, cached, timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                entry.run_id,
                entry.job_type,
                entry.provider,
                entry.model,
                entry.payload_json,
                entry.redactions_applied,
                entry.input_tokens,
                entry.output_tokens,
                entry.estimated_cost_usd,
                entry.cached,
                entry.timestamp,
            ],
        )

    def list_ai_audit(self, run_id: str | None = None) -> list[AIAuditEntry]:
        if run_id:
            rows = self.conn.execute(
                """
                SELECT run_id, job_type, provider, model, payload_json, redactions_applied,
                       input_tokens, output_tokens, estimated_cost_usd, cached, timestamp
                FROM ai_audit_log WHERE run_id = ? ORDER BY timestamp DESC
                """,
                [run_id],
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT run_id, job_type, provider, model, payload_json, redactions_applied,
                       input_tokens, output_tokens, estimated_cost_usd, cached, timestamp
                FROM ai_audit_log ORDER BY timestamp DESC
                """
            ).fetchall()
        return [
            AIAuditEntry(
                run_id=r[0],
                job_type=r[1],
                provider=r[2],
                model=r[3],
                payload_json=r[4],
                redactions_applied=r[5],
                input_tokens=r[6],
                output_tokens=r[7],
                estimated_cost_usd=r[8],
                cached=r[9],
                timestamp=r[10],
            )
            for r in rows
        ]

    def get_ai_cache(self, cache_key: str) -> str | None:
        row = self.conn.execute(
            "SELECT response_json FROM ai_cache WHERE cache_key = ?", [cache_key]
        ).fetchone()
        return str(row[0]) if row else None

    def set_ai_cache(
        self, cache_key: str, job_type: str, provider: str, model: str, response_json: str
    ) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO ai_cache (
                cache_key, job_type, provider, model, response_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [cache_key, job_type, provider, model, response_json, utc_now_iso()],
        )

    def append_activity(self, entry: ActivityLogEntry) -> None:
        self.conn.execute(
            """
            INSERT INTO activity_log (event_id, project_id, action, actor, details_json, timestamp)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                entry.event_id,
                entry.project_id,
                entry.action,
                entry.actor,
                json.dumps(entry.details, sort_keys=True),
                entry.timestamp,
            ],
        )

    def list_activity(self, project_id: str) -> list[ActivityLogEntry]:
        rows = self.conn.execute(
            """
            SELECT event_id, project_id, action, actor, details_json, timestamp
            FROM activity_log WHERE project_id = ? ORDER BY timestamp DESC
            """,
            [project_id],
        ).fetchall()
        return [
            ActivityLogEntry(
                event_id=r[0],
                project_id=r[1],
                action=r[2],
                actor=r[3],
                details=json.loads(r[4]),
                timestamp=r[5],
            )
            for r in rows
        ]

    def record_signing_key(
        self, fingerprint: str, public_key_pem: str, *, is_active: bool = True
    ) -> None:
        now = utc_now_iso()
        if is_active:
            self.conn.execute(
                "UPDATE signing_keys SET is_active = FALSE, rotated_at = COALESCE(rotated_at, ?) "
                "WHERE is_active = TRUE AND fingerprint != ?",
                [now, fingerprint],
            )
        existing = self.conn.execute(
            "SELECT fingerprint FROM signing_keys WHERE fingerprint = ?", [fingerprint]
        ).fetchone()
        if existing:
            self.conn.execute(
                "UPDATE signing_keys SET is_active = ? WHERE fingerprint = ?",
                [is_active, fingerprint],
            )
        else:
            self.conn.execute(
                """
                INSERT INTO signing_keys (fingerprint, public_key_pem, is_active, created_at, rotated_at)
                VALUES (?, ?, ?, ?, NULL)
                """,
                [fingerprint, public_key_pem, is_active, now],
            )

    def list_signing_keys(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT fingerprint, public_key_pem, is_active, created_at, rotated_at
            FROM signing_keys ORDER BY created_at DESC
            """
        ).fetchall()
        return [
            {
                "fingerprint": r[0],
                "public_key_pem": r[1],
                "is_active": r[2],
                "created_at": r[3],
                "rotated_at": r[4],
            }
            for r in rows
        ]

    def save_behavior_windows(
        self, run_id: str, windows: list[BehaviorEvidenceWindow]
    ) -> None:
        if not windows:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO behavior_windows (
                run_id, system_id, window_start, window_end, retention_days,
                query_count, source_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    w.system_id,
                    w.window_start,
                    w.window_end,
                    w.retention_days,
                    w.query_count,
                    w.source_kind,
                )
                for w in windows
            ],
        )

    def get_behavior_windows(self, run_id: str) -> list[BehaviorEvidenceWindow]:
        rows = self.conn.execute(
            """
            SELECT system_id, window_start, window_end, retention_days, query_count, source_kind
            FROM behavior_windows WHERE run_id = ? ORDER BY system_id, source_kind
            """,
            [run_id],
        ).fetchall()
        return [
            BehaviorEvidenceWindow(
                system_id=r[0],
                window_start=r[1],
                window_end=r[2],
                retention_days=r[3],
                query_count=r[4],
                source_kind=r[5],
            )
            for r in rows
        ]

    def save_system_fingerprint(
        self, project_id: str, system_id: str, fingerprint: str, run_id: str
    ) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO system_fingerprints (
                project_id, system_id, catalog_fingerprint, run_id, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            [project_id, system_id, fingerprint, run_id, utc_now_iso()],
        )

    def get_system_fingerprint(self, project_id: str, system_id: str) -> tuple[str, str] | None:
        row = self.conn.execute(
            """
            SELECT catalog_fingerprint, run_id FROM system_fingerprints
            WHERE project_id = ? AND system_id = ?
            """,
            [project_id, system_id],
        ).fetchone()
        return (str(row[0]), str(row[1])) if row else None

    def save_profile_sketches(self, run_id: str, sketches: list[ProfileSketchRecord]) -> None:
        if not sketches:
            return
        self._bulk_insert(
            """
            INSERT OR REPLACE INTO profile_sketches (
                run_id, field_urn, system_id, distinct_count, null_count,
                row_count, minhash_json, computed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    s.field_urn,
                    s.system_id,
                    s.distinct_count,
                    s.null_count,
                    s.row_count,
                    json.dumps(s.minhash),
                    s.computed_at,
                )
                for s in sketches
            ],
        )

    def get_profile_sketches(self, run_id: str) -> list[ProfileSketchRecord]:
        rows = self.conn.execute(
            """
            SELECT field_urn, system_id, distinct_count, null_count, row_count,
                   minhash_json, computed_at
            FROM profile_sketches WHERE run_id = ? ORDER BY field_urn
            """,
            [run_id],
        ).fetchall()
        return [
            ProfileSketchRecord(
                field_urn=r[0],
                system_id=r[1],
                distinct_count=r[2],
                null_count=r[3],
                row_count=r[4],
                minhash=json.loads(r[5]),
                computed_at=r[6],
            )
            for r in rows
        ]

    def save_scorer_weights(
        self,
        project_id: str,
        weights: dict[str, float],
        *,
        actor: str,
        sample_count: int,
        precision_val: float | None = None,
        recall_val: float | None = None,
    ) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(version), 0) FROM scorer_weights WHERE project_id = ?",
            [project_id],
        ).fetchone()
        next_ver = (int(row[0]) if row else 0) + 1
        self.conn.execute(
            """
            INSERT INTO scorer_weights (
                project_id, version, weights_json, actor, sample_count,
                precision_val, recall_val, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                project_id,
                next_ver,
                json.dumps(weights, sort_keys=True),
                actor,
                sample_count,
                precision_val,
                recall_val,
                utc_now_iso(),
            ],
        )
        return next_ver

    def get_latest_scorer_weights(self, project_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT version, weights_json, actor, sample_count, precision_val, recall_val, created_at
            FROM scorer_weights WHERE project_id = ? ORDER BY version DESC LIMIT 1
            """,
            [project_id],
        ).fetchone()
        if not row:
            return None
        return {
            "version": row[0],
            "weights": json.loads(row[1]),
            "actor": row[2],
            "sample_count": row[3],
            "precision_val": row[4],
            "recall_val": row[5],
            "created_at": row[6],
        }
