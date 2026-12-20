"""Synthetic / offline JSON catalog dialect pack for sample estate & ground-truth fixtures."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

from g1_concordance.models import (
    CodeSetRecord,
    ConstraintRecord,
    DatasetRecord,
    FieldRecord,
    LineageEdge,
    SystemConfig,
    urn_codeset,
    urn_dataset,
    urn_field,
    urn_lineage,
)
from g1_concordance.normalization import normalize_pg_type
from g1_concordance.plugins import (
    DialectPack,
    ExtractionBatch,
    ReadOnlyCheckResult,
    register_dialect,
)


@register_dialect
class SyntheticDialectPack(DialectPack):
    """Reads a declarative JSON metadata catalog for offline demos and tests."""

    dialect_name = "synthetic"

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        if not system.synthetic_catalog_path:
            return ReadOnlyCheckResult(
                passed=False,
                checked_schemas=system.in_scope_schemas,
                message="synthetic_catalog_path is not configured",
            )
        p = Path(system.synthetic_catalog_path)
        if not p.exists():
            return ReadOnlyCheckResult(
                passed=False,
                checked_schemas=system.in_scope_schemas,
                message=f"Synthetic catalog file not found: {p}",
            )
        return ReadOnlyCheckResult(
            passed=True,
            checked_schemas=system.in_scope_schemas,
            message="Synthetic offline catalog verified read-only.",
        )

    def compute_catalog_fingerprint(
        self, system: SystemConfig, password: str | None = None
    ) -> str | None:
        if not system.synthetic_catalog_path:
            return None
        p = Path(system.synthetic_catalog_path)
        if not p.exists():
            return None
        return hashlib.sha256(p.read_bytes()).hexdigest()

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        if not system.synthetic_catalog_path:
            raise FileNotFoundError(
                f"System '{system.system_id}' requires synthetic_catalog_path for synthetic dialect"
            )
        raw = json.loads(Path(system.synthetic_catalog_path).read_text(encoding="utf-8"))
        in_scope = {s.lower() for s in system.in_scope_schemas}

        datasets: list[DatasetRecord] = []
        fields: list[FieldRecord] = []
        constraints: list[ConstraintRecord] = []
        codesets: list[CodeSetRecord] = []
        lineage_edges: list[LineageEdge] = []

        for tbl in raw.get("tables", []):
            schema = tbl.get("schema", "public")
            if in_scope and schema.lower() not in in_scope:
                continue
            table_name = tbl["name"]
            ds_urn = urn_dataset(system.system_id, schema, table_name)
            cols = tbl.get("columns", [])
            datasets.append(
                DatasetRecord(
                    dataset_urn=ds_urn,
                    system_id=system.system_id,
                    logical_system=system.logical_system,
                    environment=system.environment.value,
                    schema_name=schema,
                    table_name=table_name,
                    object_type=tbl.get("object_type", "TABLE"),
                    comment=tbl.get("comment"),
                    view_sql=tbl.get("view_sql"),
                    owner=tbl.get("owner") or system.owner,
                    column_count=len(cols),
                )
            )
            for idx, col in enumerate(cols, start=1):
                col_name = col["name"]
                f_urn = urn_field(system.system_id, schema, table_name, col_name)
                enums = list(col.get("enum_values") or [])
                raw_type = col.get("type", "varchar")
                fields.append(
                    FieldRecord(
                        field_urn=f_urn,
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        schema_name=schema,
                        table_name=table_name,
                        column_name=col_name,
                        ordinal_position=idx,
                        raw_type=raw_type,
                        canonical_type=normalize_pg_type(raw_type, has_enum=bool(enums)),
                        max_length=col.get("max_length"),
                        numeric_precision=col.get("numeric_precision"),
                        numeric_scale=col.get("numeric_scale"),
                        nullable=col.get("nullable", True),
                        is_primary_key=bool(col.get("is_primary_key", False)),
                        is_foreign_key=bool(col.get("is_foreign_key", False)),
                        is_unique=bool(col.get("is_unique", False)),
                        default_expr=col.get("default"),
                        comment=col.get("comment"),
                        enum_values=enums,
                    )
                )
                if enums:
                    codesets.append(
                        CodeSetRecord(
                            codeset_urn=urn_codeset(system.system_id, schema, table_name, col_name),
                            field_urn=f_urn,
                            system_id=system.system_id,
                            name=col.get("codeset_name", f"{col_name}_enum"),
                            values=enums,
                            source_kind="ENUM",
                        )
                    )
            for fk in tbl.get("foreign_keys", []):
                ref_schema = fk.get("ref_schema", schema)
                ref_table = fk["ref_table"]
                ref_ds_urn = urn_dataset(system.system_id, ref_schema, ref_table)
                cname = fk.get("name", f"fk_{table_name}_{ref_table}")
                constraints.append(
                    ConstraintRecord(
                        constraint_urn=f"{ds_urn}:constraint:{cname}",
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        constraint_name=cname,
                        constraint_type="FOREIGN_KEY",
                        columns=list(fk.get("columns", [])),
                        ref_dataset_urn=ref_ds_urn,
                        ref_columns=list(fk.get("ref_columns", [])),
                    )
                )
                lineage_edges.append(
                    LineageEdge(
                        edge_urn=urn_lineage(ds_urn, ref_ds_urn),
                        source_urn=ds_urn,
                        target_urn=ref_ds_urn,
                        edge_type="FOREIGN_KEY",
                        weight=1.0,
                    )
                )
            for dep in tbl.get("view_dependencies", []):
                ref_ds_urn = urn_dataset(
                    system.system_id, dep.get("schema", schema), dep["table"]
                )
                lineage_edges.append(
                    LineageEdge(
                        edge_urn=urn_lineage(ds_urn, ref_ds_urn),
                        source_urn=ds_urn,
                        target_urn=ref_ds_urn,
                        edge_type="VIEW_DEPENDENCY",
                        weight=1.0,
                    )
                )

        yield ExtractionBatch(
            datasets=datasets,
            fields=fields,
            constraints=constraints,
            codesets=codesets,
            lineage_edges=lineage_edges,
        )
