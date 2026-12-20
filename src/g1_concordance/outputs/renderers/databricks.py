"""§3A vocabulary rendering: Databricks (Unity Catalog business definitions & Genie metrics).

Renders decided concepts honestly in Databricks' vocabulary (Unity Catalog
table/column definitions and Genie metric/join definitions) rather than forcing
Databricks into an object/link ontology model.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from g1_concordance.outputs.renderers.base import BuildPackRenderer, CanonicalBuildPack

_RENDERING_NOTE = (
    "Decided ontology build pack content rendered in the vocabulary of Databricks Unity Catalog "
    "and Genie. This is a static vocabulary rendering for human-led governance authoring—not an "
    "automated import, integration, or endorsement."
)


class DatabricksRenderer(BuildPackRenderer):
    """Renders decided concepts in Databricks Unity Catalog & Genie vocabulary."""

    renderer_id = "databricks"
    vocabulary_label = "Rendered in the vocabulary of Databricks (Unity Catalog & Genie)"

    def render(self, canonical_pack: CanonicalBuildPack, output_dir: Path) -> list[Path]:
        output_dir.mkdir(parents=True, exist_ok=True)

        props_by_object: dict[str, list[dict[str, Any]]] = {}
        for prop in canonical_pack.properties:
            props_by_object.setdefault(prop["object_api_name"], []).append(prop)

        table_definitions: list[dict[str, Any]] = []
        for obj in canonical_pack.objects:
            obj_props = props_by_object.get(obj["api_name"], [])
            table_definitions.append(
                {
                    "business_term": obj["display_name"],
                    "canonical_identifier": obj["api_name"],
                    "concept_urn": obj["concept_urn"],
                    "primary_key_property": obj["primary_key"],
                    "source_tables": obj["source_datasets"],
                    "key_columns": obj["key_columns"],
                    "decision_refs": obj["decision_refs"],
                    "column_definitions": [
                        {
                            "business_column": p["display_name"],
                            "canonical_column": p["api_name"],
                            "concept_urn": p["concept_urn"],
                            "canonical_type": p["canonical_type"],
                            "datatype_evidence": p["datatype_evidence"],
                            "value_shape": p["value_shape"],
                            "source_columns": p["source_columns"],
                            "decision_refs": p["decision_refs"],
                        }
                        for p in obj_props
                    ],
                }
            )

        uc_doc = {
            "schema_version": "1.0.0",
            "renderer_id": self.renderer_id,
            "rendering_note": _RENDERING_NOTE,
            "decided_only_enforced": True,
            "run_id": canonical_pack.run_id,
            "table_definitions": table_definitions,
        }

        # Genie metrics: count metrics per decided business table + additive measure candidates
        metrics: list[dict[str, Any]] = []
        for obj in canonical_pack.objects:
            metrics.append(
                {
                    "metric_name": f"{obj['api_name']}_count",
                    "display_name": f"Total {obj['display_name']} Count",
                    "aggregation": "COUNT_DISTINCT",
                    "target_term": obj["api_name"],
                    "target_column": obj["primary_key"],
                    "source_tables": obj["source_datasets"],
                    "decision_refs": obj["decision_refs"],
                }
            )
            for p in props_by_object.get(obj["api_name"], []):
                if p["canonical_type"] in {"DECIMAL", "INTEGER"} and p["api_name"] != obj["primary_key"]:
                    metrics.append(
                        {
                            "metric_name": f"{obj['api_name']}_{p['api_name']}_sum",
                            "display_name": f"Total {obj['display_name']} {p['display_name']}",
                            "aggregation": "SUM",
                            "target_term": obj["api_name"],
                            "target_column": p["api_name"],
                            "canonical_type": p["canonical_type"],
                            "source_columns": p["source_columns"],
                            "decision_refs": sorted(
                                set(obj["decision_refs"]) | set(p["decision_refs"])
                            ),
                        }
                    )

        join_specifications = [
            {
                "join_name": lnk["api_name"],
                "left_term": lnk["from_object"],
                "right_term": lnk["to_object"],
                "cardinality": lnk["cardinality"],
                "join_columns": lnk["join_properties"],
                "evidence_edges": lnk["evidence_edges"],
                "decision_refs": sorted(
                    set(lnk["from_decision_refs"]) | set(lnk["to_decision_refs"])
                ),
            }
            for lnk in canonical_pack.links
        ]

        genie_doc = {
            "schema_version": "1.0.0",
            "renderer_id": self.renderer_id,
            "rendering_note": _RENDERING_NOTE,
            "decided_only_enforced": True,
            "run_id": canonical_pack.run_id,
            "metrics": metrics,
            "join_specifications": join_specifications,
        }

        p_uc = output_dir / "unity_catalog_definitions.json"
        p_genie = output_dir / "genie_metrics.json"
        p_uc.write_text(json.dumps(uc_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        p_genie.write_text(json.dumps(genie_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return [p_uc, p_genie]
