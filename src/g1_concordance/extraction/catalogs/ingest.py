"""Existing-catalog REST ingest adapters (Microsoft Purview / Atlas & Collibra)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx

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


@register_dialect
class PurviewCatalogPack(DialectPack):
    """Read metadata & lineage from Microsoft Purview / Apache Atlas REST API."""

    dialect_name = "purview"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _base_url(self, system: SystemConfig) -> str:
        return str(system.saas_config.get("endpoint") or f"https://{system.host}").rstrip("/")

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        headers = {"Authorization": f"Bearer {password or ''}"}
        kwargs: dict[str, Any] = {"timeout": 30.0}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        with httpx.Client(**kwargs) as client:
            resp = client.get(f"{self._base_url(system)}/datamap/api/atlas/v2/types/typedefs/headers", headers=headers)
            resp.raise_for_status()
        return ReadOnlyCheckResult(
            passed=True,
            checked_schemas=system.in_scope_schemas,
            message="Microsoft Purview / Atlas API reachable (read-only metadata query).",
        )

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        headers = {"Authorization": f"Bearer {password or ''}"}
        kwargs: dict[str, Any] = {"timeout": 30.0}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        with httpx.Client(**kwargs) as client:
            resp = client.get(f"{self._base_url(system)}/datamap/api/atlas/v2/entity/bulk", headers=headers)
            resp.raise_for_status()
            payload = resp.json()

        entities = payload.get("entities", [])
        datasets: list[DatasetRecord] = []
        fields: list[FieldRecord] = []
        lineage_edges: list[LineageEdge] = []
        guid_to_urn: dict[str, str] = {}

        for ent in entities:
            attrs = ent.get("attributes", {})
            qname = str(attrs.get("qualifiedName") or attrs.get("name") or "")
            parts = qname.split(".")
            schema_name = parts[-2] if len(parts) >= 2 else "purview"
            table_name = str(attrs.get("name") or parts[-1])
            ds_urn = urn_dataset(system.system_id, schema_name, table_name)
            if ent.get("guid"):
                guid_to_urn[str(ent["guid"])] = ds_urn
            cols = ent.get("columns") or attrs.get("columns") or []
            datasets.append(
                DatasetRecord(
                    dataset_urn=ds_urn,
                    system_id=system.system_id,
                    logical_system=system.logical_system,
                    environment=system.environment.value,
                    schema_name=schema_name,
                    table_name=table_name,
                    object_type="CATALOG_DATASET",
                    comment=attrs.get("description"),
                    owner=attrs.get("owner") or system.owner,
                    column_count=len(cols),
                )
            )
            for idx, col in enumerate(cols, start=1):
                cname = str(col.get("name", ""))
                ctype = str(col.get("dataType") or col.get("type") or "varchar")
                fields.append(
                    FieldRecord(
                        field_urn=urn_field(system.system_id, schema_name, table_name, cname),
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        schema_name=schema_name,
                        table_name=table_name,
                        column_name=cname,
                        ordinal_position=idx,
                        raw_type=ctype,
                        canonical_type=normalize_pg_type(ctype),
                        comment=col.get("description"),
                    )
                )

        for rel in payload.get("lineage", []):
            src_u = guid_to_urn.get(str(rel.get("fromEntityId", "")))
            tgt_u = guid_to_urn.get(str(rel.get("toEntityId", "")))
            if src_u and tgt_u:
                lineage_edges.append(
                    LineageEdge(
                        edge_urn=urn_lineage(src_u, tgt_u),
                        source_urn=src_u,
                        target_urn=tgt_u,
                        edge_type="DECLARED_ETL",
                        weight=1.0,
                    )
                )

        yield ExtractionBatch(datasets=datasets, fields=fields, lineage_edges=lineage_edges)


@register_dialect
class CollibraCatalogPack(DialectPack):
    """Read metadata assets, attributes, and relations from Collibra REST API."""

    dialect_name = "collibra"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _base_url(self, system: SystemConfig) -> str:
        return str(system.saas_config.get("endpoint") or f"https://{system.host}").rstrip("/")

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        headers = {"Authorization": f"Bearer {password or ''}"}
        kwargs: dict[str, Any] = {"timeout": 30.0}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        with httpx.Client(**kwargs) as client:
            resp = client.get(f"{self._base_url(system)}/rest/2.0/application/info", headers=headers)
            resp.raise_for_status()
        return ReadOnlyCheckResult(
            passed=True,
            checked_schemas=system.in_scope_schemas,
            message="Collibra REST API reachable (read-only metadata query).",
        )

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        headers = {"Authorization": f"Bearer {password or ''}"}
        kwargs: dict[str, Any] = {"timeout": 30.0}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        with httpx.Client(**kwargs) as client:
            resp = client.get(f"{self._base_url(system)}/rest/2.0/assets", headers=headers)
            resp.raise_for_status()
            assets = resp.json().get("results", [])

        datasets: list[DatasetRecord] = []
        fields: list[FieldRecord] = []
        for asset in assets:
            atype = str((asset.get("type") or {}).get("name", "")).lower()
            if atype not in {"table", "view", "dataset"}:
                continue
            domain = str((asset.get("domain") or {}).get("name") or "collibra")
            tname = str(asset.get("name", ""))
            ds_urn = urn_dataset(system.system_id, domain, tname)
            cols = asset.get("columns", [])
            datasets.append(
                DatasetRecord(
                    dataset_urn=ds_urn,
                    system_id=system.system_id,
                    logical_system=system.logical_system,
                    environment=system.environment.value,
                    schema_name=domain,
                    table_name=tname,
                    object_type="CATALOG_DATASET",
                    comment=asset.get("description"),
                    owner=system.owner,
                    column_count=len(cols),
                )
            )
            for idx, col in enumerate(cols, start=1):
                cname = str(col.get("name", ""))
                ctype = str(col.get("dataType", "varchar"))
                fields.append(
                    FieldRecord(
                        field_urn=urn_field(system.system_id, domain, tname, cname),
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        schema_name=domain,
                        table_name=tname,
                        column_name=cname,
                        ordinal_position=idx,
                        raw_type=ctype,
                        canonical_type=normalize_pg_type(ctype),
                        comment=col.get("description"),
                    )
                )
        yield ExtractionBatch(datasets=datasets, fields=fields)
