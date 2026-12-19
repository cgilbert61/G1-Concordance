"""Estate-wide search across all scanned systems (datasets, fields, concepts, code sets)."""

from __future__ import annotations

from typing import Any

from g1_concordance.storage.base import GraphStore


def search_estate(
    store: GraphStore,
    run_id: str,
    query: str,
    *,
    kind: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Search tables, columns, concepts, and code sets across every scanned system."""
    q = query.strip().lower()
    if not q:
        return []
    hits: list[dict[str, Any]] = []

    if kind in {None, "concept", "concepts"}:
        for c in store.get_concepts(run_id):
            if q in c.name.lower() or q in c.concept_urn.lower() or q in (c.definition or "").lower():
                hits.append(
                    {
                        "kind": "concept",
                        "tier": c.tier.value,
                        "name": c.name,
                        "urn": c.concept_urn,
                        "system_id": ",".join(sorted({m.system_id for m in c.members})),
                        "detail": f"{c.member_count} members (min cohesion {c.min_pairwise_score:.2f})",
                    }
                )

    if kind in {None, "dataset", "table", "tables"}:
        for d in store.get_datasets(run_id):
            if (
                q in d.table_name.lower()
                or q in d.schema_name.lower()
                or q in (d.comment or "").lower()
            ):
                hits.append(
                    {
                        "kind": "dataset",
                        "tier": "entity",
                        "name": f"{d.schema_name}.{d.table_name}",
                        "urn": d.dataset_urn,
                        "system_id": d.system_id,
                        "detail": f"{d.object_type} ({d.column_count} cols)",
                    }
                )

    if kind in {None, "field", "column", "columns"}:
        for f in store.get_fields(run_id):
            if (
                q in f.column_name.lower()
                or q in f.table_name.lower()
                or q in (f.comment or "").lower()
            ):
                hits.append(
                    {
                        "kind": "field",
                        "tier": "attribute",
                        "name": f"{f.schema_name}.{f.table_name}.{f.column_name}",
                        "urn": f.field_urn,
                        "system_id": f.system_id,
                        "detail": f"{f.raw_type} ({f.canonical_type.value})",
                    }
                )

    if kind in {None, "codeset", "codesets"}:
        for cs in store.get_codesets(run_id):
            if q in cs.name.lower() or any(q in v.lower() for v in cs.values):
                hits.append(
                    {
                        "kind": "codeset",
                        "tier": "attribute",
                        "name": cs.name,
                        "urn": cs.codeset_urn,
                        "system_id": cs.system_id,
                        "detail": f"values={cs.values[:8]}",
                    }
                )

    hits.sort(key=lambda h: (h["kind"], h["system_id"], h["name"], h["urn"]))
    return hits[:limit]
