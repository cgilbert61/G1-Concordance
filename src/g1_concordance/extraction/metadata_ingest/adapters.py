"""Thin DataHub & OpenMetadata metadata ingest adapters (Phase 3).

Because G1 Concordance's internal dataset / field / lineage URN model was
designed with DataHub and OpenMetadata in mind, these adapters are thin
translations rather than re-modeling.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from g1_concordance.models import (
    DatasetRecord,
    FieldRecord,
    LineageEdge,
    SystemConfig,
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

_DATAHUB_URN_RE = re.compile(r"urn:li:dataset:\(urn:li:dataPlatform:([^,]+),([^,]+),([^)]+)\)")


def _parse_datahub_dataset_urn(raw_urn: str) -> tuple[str, str]:
    m = _DATAHUB_URN_RE.match(raw_urn)
    if m:
        full_name = m.group(2)
        parts = full_name.split(".")
        if len(parts) >= 2:
            return parts[-2], parts[-1]
        return m.group(1), full_name
    parts = raw_urn.split(".")
    return (parts[-2], parts[-1]) if len(parts) >= 2 else ("datahub", raw_urn)


def translate_datahub_records(
    records: list[dict[str, Any]], system: SystemConfig
) -> ExtractionBatch:
    """Thin translation of DataHub MCE/MCP dataset records into Concordance ExtractionBatch."""
    datasets: list[DatasetRecord] = []
    fields: list[FieldRecord] = []
    lineage_edges: list[LineageEdge] = []

    for rec in records:
        raw_urn = str(rec.get("urn") or rec.get("entityUrn") or "")
        schema_name, table_name = _parse_datahub_dataset_urn(raw_urn)
        ds_urn = urn_dataset(system.system_id, schema_name, table_name)

        aspects = rec.get("aspects") or {}
        props = aspects.get("datasetProperties") or rec.get("datasetProperties") or {}
        schema_meta = aspects.get("schemaMetadata") or rec.get("schemaMetadata") or {}
        raw_fields = schema_meta.get("fields") or []
        pks = set(schema_meta.get("primaryKeys") or [])

        datasets.append(
            DatasetRecord(
                dataset_urn=ds_urn,
                system_id=system.system_id,
                logical_system=system.logical_system,
                environment=system.environment.value,
                schema_name=schema_name,
                table_name=table_name,
                object_type="DATAHUB_DATASET",
                comment=props.get("description"),
                owner=system.owner,
                column_count=len(raw_fields),
            )
        )
        for idx, f in enumerate(raw_fields, start=1):
            col_name = str(f.get("fieldPath", "")).split(".")[-1]
            raw_type = str(f.get("nativeDataType") or f.get("type") or "varchar")
            fields.append(
                FieldRecord(
                    field_urn=urn_field(system.system_id, schema_name, table_name, col_name),
                    dataset_urn=ds_urn,
                    system_id=system.system_id,
                    schema_name=schema_name,
                    table_name=table_name,
                    column_name=col_name,
                    ordinal_position=idx,
                    raw_type=raw_type,
                    canonical_type=normalize_pg_type(raw_type),
                    nullable=bool(f.get("nullable", True)),
                    is_primary_key=(col_name in pks),
                    comment=f.get("description"),
                )
            )

        up_lineage = aspects.get("upstreamLineage") or rec.get("upstreamLineage") or {}
        for up in up_lineage.get("upstreams") or []:
            up_sch, up_tbl = _parse_datahub_dataset_urn(str(up.get("dataset", "")))
            up_urn = urn_dataset(system.system_id, up_sch, up_tbl)
            lineage_edges.append(
                LineageEdge(
                    edge_urn=urn_lineage(ds_urn, up_urn),
                    source_urn=ds_urn,
                    target_urn=up_urn,
                    edge_type="DECLARED_ETL",
                    weight=1.0,
                )
            )

    return ExtractionBatch(datasets=datasets, fields=fields, lineage_edges=lineage_edges)


def translate_openmetadata_tables(
    tables: list[dict[str, Any]], system: SystemConfig
) -> ExtractionBatch:
    """Thin translation of OpenMetadata Table JSON entities into Concordance ExtractionBatch."""
    datasets: list[DatasetRecord] = []
    fields: list[FieldRecord] = []
    lineage_edges: list[LineageEdge] = []

    for tbl in tables:
        fqn = str(tbl.get("fullyQualifiedName") or "")
        parts = fqn.split(".") if fqn else []
        schema_name = (
            str((tbl.get("databaseSchema") or {}).get("name"))
            if isinstance(tbl.get("databaseSchema"), dict) and tbl["databaseSchema"].get("name")
            else (parts[-2] if len(parts) >= 2 else "openmetadata")
        )
        table_name = str(tbl.get("name") or (parts[-1] if parts else "unknown"))
        ds_urn = urn_dataset(system.system_id, schema_name, table_name)
        cols = tbl.get("columns") or []
        datasets.append(
            DatasetRecord(
                dataset_urn=ds_urn,
                system_id=system.system_id,
                logical_system=system.logical_system,
                environment=system.environment.value,
                schema_name=schema_name,
                table_name=table_name,
                object_type=str(tbl.get("tableType") or "TABLE"),
                comment=tbl.get("description"),
                owner=system.owner,
                column_count=len(cols),
            )
        )
        for idx, col in enumerate(cols, start=1):
            cname = str(col.get("name", ""))
            dtype = str(col.get("dataTypeDisplay") or col.get("dataType") or "VARCHAR")
            constraint = str(col.get("constraint") or "").upper()
            fields.append(
                FieldRecord(
                    field_urn=urn_field(system.system_id, schema_name, table_name, cname),
                    dataset_urn=ds_urn,
                    system_id=system.system_id,
                    schema_name=schema_name,
                    table_name=table_name,
                    column_name=cname,
                    ordinal_position=idx,
                    raw_type=dtype,
                    canonical_type=normalize_pg_type(dtype),
                    max_length=col.get("dataLength"),
                    nullable=(constraint != "NOT_NULL" and constraint != "PRIMARY_KEY"),
                    is_primary_key=(constraint == "PRIMARY_KEY"),
                    is_unique=(constraint in {"PRIMARY_KEY", "UNIQUE"}),
                    comment=col.get("description"),
                )
            )
        for edge in tbl.get("upstreamLineage") or []:
            up_fqn = str(edge.get("fullyQualifiedName") or "")
            up_parts = up_fqn.split(".")
            up_sch = up_parts[-2] if len(up_parts) >= 2 else schema_name
            up_tbl = up_parts[-1] if up_parts else up_fqn
            up_urn = urn_dataset(system.system_id, up_sch, up_tbl)
            lineage_edges.append(
                LineageEdge(
                    edge_urn=urn_lineage(ds_urn, up_urn),
                    source_urn=ds_urn,
                    target_urn=up_urn,
                    edge_type="DECLARED_ETL",
                    weight=1.0,
                )
            )

    return ExtractionBatch(datasets=datasets, fields=fields, lineage_edges=lineage_edges)


@register_dialect
class DataHubIngestPack(DialectPack):
    """Ingest metadata exported by DataHub ingestion connectors (JSON/MCE file)."""

    dialect_name = "datahub"

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        p = system.catalog_ingest_path or system.synthetic_catalog_path
        ok = bool(p and Path(p).exists())
        return ReadOnlyCheckResult(
            passed=ok,
            checked_schemas=system.in_scope_schemas,
            message="DataHub metadata export readable." if ok else f"DataHub ingest path not found: {p}",
        )

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        p = system.catalog_ingest_path or system.synthetic_catalog_path
        if not p:
            raise FileNotFoundError("DataHub ingest requires catalog_ingest_path")
        raw = json.loads(Path(p).read_text(encoding="utf-8"))
        records = raw if isinstance(raw, list) else raw.get("datasets", [])
        yield translate_datahub_records(records, system)


@register_dialect
class OpenMetadataIngestPack(DialectPack):
    """Ingest metadata exported by OpenMetadata ingestion connectors (JSON file)."""

    dialect_name = "openmetadata"

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        p = system.catalog_ingest_path or system.synthetic_catalog_path
        ok = bool(p and Path(p).exists())
        return ReadOnlyCheckResult(
            passed=ok,
            checked_schemas=system.in_scope_schemas,
            message="OpenMetadata export readable." if ok else f"OpenMetadata ingest path not found: {p}",
        )

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        p = system.catalog_ingest_path or system.synthetic_catalog_path
        if not p:
            raise FileNotFoundError("OpenMetadata ingest requires catalog_ingest_path")
        raw = json.loads(Path(p).read_text(encoding="utf-8"))
        tables = raw if isinstance(raw, list) else raw.get("data", raw.get("tables", []))
        yield translate_openmetadata_tables(tables, system)
