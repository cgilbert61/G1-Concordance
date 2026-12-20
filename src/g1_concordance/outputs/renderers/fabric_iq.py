"""§3A vocabulary rendering: Microsoft Fabric IQ (entities, properties, relationships)."""

from __future__ import annotations

import json
from pathlib import Path

from g1_concordance.outputs.renderers.base import BuildPackRenderer, CanonicalBuildPack

_RENDERING_NOTE = (
    "Decided ontology build pack content rendered in the vocabulary of Microsoft Fabric IQ. "
    "This is a static vocabulary rendering for human-led ontology authoring—not an automated "
    "import, integration, or endorsement."
)


class MicrosoftFabricIQRenderer(BuildPackRenderer):
    """Renders decided objects, properties, and links in Microsoft Fabric IQ's vocabulary."""

    renderer_id = "microsoft-fabric-iq"
    vocabulary_label = "Rendered in the vocabulary of Microsoft Fabric IQ"

    def render(self, canonical_pack: CanonicalBuildPack, output_dir: Path) -> list[Path]:
        output_dir.mkdir(parents=True, exist_ok=True)

        entities_doc = {
            "schema_version": "1.0.0",
            "renderer_id": self.renderer_id,
            "rendering_note": _RENDERING_NOTE,
            "decided_only_enforced": True,
            "run_id": canonical_pack.run_id,
            "entities": [
                {
                    "entity_name": obj["api_name"],
                    "display_name": obj["display_name"],
                    "concept_urn": obj["concept_urn"],
                    "entity_key": obj["primary_key"],
                    "display_property": obj["title_property"],
                    "bound_source_datasets": obj["source_datasets"],
                    "key_columns": obj["key_columns"],
                    "decision_refs": obj["decision_refs"],
                }
                for obj in canonical_pack.objects
            ],
        }

        properties_doc = {
            "schema_version": "1.0.0",
            "renderer_id": self.renderer_id,
            "rendering_note": _RENDERING_NOTE,
            "decided_only_enforced": True,
            "run_id": canonical_pack.run_id,
            "properties": [
                {
                    "property_name": prop["api_name"],
                    "display_name": prop["display_name"],
                    "entity_name": prop["object_api_name"],
                    "concept_urn": prop["concept_urn"],
                    "data_type": prop["canonical_type"],
                    "datatype_evidence": prop["datatype_evidence"],
                    "value_shape": prop["value_shape"],
                    "bound_source_columns": prop["source_columns"],
                    "decision_refs": prop["decision_refs"],
                }
                for prop in canonical_pack.properties
            ],
        }

        relationships_doc = {
            "schema_version": "1.0.0",
            "renderer_id": self.renderer_id,
            "rendering_note": _RENDERING_NOTE,
            "decided_only_enforced": True,
            "run_id": canonical_pack.run_id,
            "relationships": [
                {
                    "relationship_name": lnk["api_name"],
                    "source_entity": lnk["from_object"],
                    "target_entity": lnk["to_object"],
                    "cardinality": lnk["cardinality"],
                    "join_keys": lnk["join_properties"],
                    "evidence_edges": lnk["evidence_edges"],
                    "source_decision_refs": lnk["from_decision_refs"],
                    "target_decision_refs": lnk["to_decision_refs"],
                    "decision_refs": sorted(
                        set(lnk["from_decision_refs"]) | set(lnk["to_decision_refs"])
                    ),
                }
                for lnk in canonical_pack.links
            ],
        }

        p_ent = output_dir / "entities.json"
        p_prop = output_dir / "properties.json"
        p_rel = output_dir / "relationships.json"
        p_ent.write_text(json.dumps(entities_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        p_prop.write_text(json.dumps(properties_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        p_rel.write_text(json.dumps(relationships_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return [p_ent, p_prop, p_rel]
