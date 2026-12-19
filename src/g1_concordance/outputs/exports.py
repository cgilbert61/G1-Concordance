"""Versioned JSON/CSV output writers and Draft 2020-12 schema validation."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import jsonschema

from g1_concordance.models import (
    ConceptRecord,
    ConflictRecord,
    RunProvenance,
    SignedCoverageStatement,
)
from g1_concordance.security.jcs import jcs_dumps


def _locate_schema(filename: str) -> Path:
    # 1. Bundled inside wheel (g1_concordance/_schemas)
    bundled = Path(__file__).resolve().parents[1] / "_schemas" / filename
    if bundled.exists():
        return bundled
    # 2. Source repository root (schemas/)
    repo_root = Path(__file__).resolve().parents[3] / "schemas" / filename
    if repo_root.exists():
        return repo_root
    raise FileNotFoundError(f"Schema file not found: {filename}")


def validate_against_schema(document: dict[str, Any], schema_filename: str) -> None:
    schema = json.loads(_locate_schema(schema_filename).read_text(encoding="utf-8"))
    jsonschema.validate(instance=document, schema=schema)


def build_cross_reference_doc(
    provenance: RunProvenance, concepts: list[ConceptRecord]
) -> dict[str, Any]:
    mappings: list[dict[str, Any]] = []
    for concept in sorted(concepts, key=lambda c: (c.tier.value, c.concept_urn)):
        for m in sorted(concept.members, key=lambda x: x.member_urn):
            mappings.append(
                {
                    "concept_urn": concept.concept_urn,
                    "concept_name": concept.name,
                    "tier": concept.tier.value,
                    "member_urn": m.member_urn,
                    "system_id": m.system_id,
                    "schema_name": m.schema_name,
                    "table_name": m.table_name,
                    "column_name": m.column_name,
                    "canonical_type": m.canonical_type,
                    "cohesion_score": m.cohesion_score,
                    "is_boilerplate": m.is_boilerplate,
                    "reduced_signal": concept.reduced_signal,
                }
            )
    doc = {
        "schema_version": "1.0.0",
        "run_provenance": provenance.model_dump(mode="json"),
        "mappings": mappings,
    }
    validate_against_schema(doc, "cross_reference.v1.json")
    return doc


def build_decision_queue_doc(
    provenance: RunProvenance, conflicts: list[ConflictRecord]
) -> dict[str, Any]:
    items = [
        {
            "conflict_id": c.conflict_id,
            "concept_urn": c.concept_urn,
            "concept_name": c.concept_name,
            "tier": c.tier.value,
            "conflict_type": c.conflict_type,
            "blast_radius": c.blast_radius,
            "owner": c.owner,
            "evidence_hash": c.evidence_hash,
            "member_pairs": [[a, b] for a, b in c.member_pairs],
            "question": c.question,
            "question_ai_generated": c.question_ai_generated,
            "definitions": c.definitions,
        }
        for c in sorted(conflicts, key=lambda x: (-x.blast_radius, x.conflict_id))
    ]
    doc = {
        "schema_version": "1.0.0",
        "run_provenance": provenance.model_dump(mode="json"),
        "items": items,
    }
    validate_against_schema(doc, "decision_queue.v1.json")
    return doc


def write_cross_reference_files(output_dir: Path, doc: dict[str, Any]) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "cross_reference.json"
    csv_path = output_dir / "cross_reference.csv"
    json_path.write_text(jcs_dumps(doc) + "\n", encoding="utf-8")

    fieldnames = [
        "concept_urn",
        "concept_name",
        "tier",
        "member_urn",
        "system_id",
        "schema_name",
        "table_name",
        "column_name",
        "canonical_type",
        "cohesion_score",
        "is_boilerplate",
        "reduced_signal",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in doc["mappings"]:
            writer.writerow(row)
    return json_path, csv_path


def write_decision_queue_files(output_dir: Path, doc: dict[str, Any]) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "decision_queue.json"
    csv_path = output_dir / "decision_queue.csv"
    json_path.write_text(jcs_dumps(doc) + "\n", encoding="utf-8")

    fieldnames = [
        "conflict_id",
        "concept_urn",
        "concept_name",
        "tier",
        "conflict_type",
        "blast_radius",
        "owner",
        "evidence_hash",
        "question",
        "question_ai_generated",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for item in doc["items"]:
            writer.writerow({k: item.get(k) for k in fieldnames})
    return json_path, csv_path


def write_signed_coverage_statement(
    output_dir: Path, signed: SignedCoverageStatement
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    doc = signed.model_dump(mode="json")
    validate_against_schema(doc, "coverage_statement.v1.json")
    out_path = output_dir / "coverage_statement.json"
    out_path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out_path
