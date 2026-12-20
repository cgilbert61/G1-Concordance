"""Ontology Build Pack exporter & cryptographic verifier.

Exports a decided-only Ontology Build Pack strictly from a completed run's
stored DuckDB graph and signed coverage statement hash — zero rescanning and
zero extractor calls.

Claims discipline:
G1 Concordance exports an ontology build pack from decided concepts. The
canonical files use a Foundry-reference field shape as a static rendering for
human-led authoring — not a one-click Foundry import, integration, or
endorsement.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import tempfile
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jinja2 import Template

from g1_concordance.models import (
    ConceptRecord,
    ConceptTier,
    ConflictRecord,
    ConstraintRecord,
    DatasetRecord,
    DecisionRecord,
    DecisionVerdict,
    FieldRecord,
    LineageEdge,
    ProfileSketchRecord,
    canonical_pair,
    utc_now_iso,
)
from g1_concordance.outputs.exports import validate_against_schema
from g1_concordance.outputs.renderers import (
    DEFAULT_RENDERERS,
    BuildPackRenderer,
    CanonicalBuildPack,
)
from g1_concordance.security import (
    SigningKeyPair,
    jcs_dumps_bytes,
    sign_canonical_payload,
    verify_canonical_envelope,
)
from g1_concordance.storage.base import GraphStore

_API_NAME_RE = re.compile(r"[^a-zA-Z0-9]+")
_LINK_EDGE_TYPES = {"FOREIGN_KEY", "OBSERVED_JOIN", "STORED_PROC_JOIN"}

FIELD_SHAPE_NOTE = (
    "Canonical files (objects.json, properties.json, links.json) are rendered in a "
    "Foundry-reference field shape for human-led ontology authoring. This pack is an "
    "evidence-backed build pack exported from decided concepts — not an automated or "
    "one-click platform import, integration, or vendor endorsement."
)


@dataclass(frozen=True)
class BuildPackExportResult:
    output_path: Path
    as_zip: bool
    run_id: str
    manifest_sha256: str
    decided_objects: int
    decided_properties: int
    decided_links: int
    candidate_concepts: int
    candidate_links: int
    decisions_included: int
    renderings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class BuildPackVerificationResult:
    valid: bool
    signature_valid: bool
    fingerprint: str
    trusted_fingerprint_matched: bool | None
    files_verified: int
    mismatched_files: list[str] = field(default_factory=list)
    missing_files: list[str] = field(default_factory=list)
    unlisted_files: list[str] = field(default_factory=list)
    reason: str = ""
    signature_status: str = "single-signed"
    dual_verified: bool = False
    ed25519_valid: bool = False
    mldsa65_valid: bool | None = None
    mldsa65_fingerprint: str | None = None
    verified_algorithms: tuple[str, ...] = ()


def _to_api_name(raw: str) -> str:
    cleaned = _API_NAME_RE.sub("_", raw.strip().lower()).strip("_")
    return cleaned or "unnamed"


def _to_display_name(raw: str) -> str:
    parts = [p for p in _API_NAME_RE.split(raw.strip()) if p]
    return " ".join(p.capitalize() for p in parts) if parts else "Unnamed"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def compute_concept_evidence_hash(
    concept: ConceptRecord,
    datasets_by_urn: dict[str, DatasetRecord],
    fields_by_urn: dict[str, FieldRecord],
) -> str:
    """Deterministic SHA-256[:24] evidence hash for a concept's current run definitions."""
    if concept.tier == ConceptTier.ENTITY:
        defs = [
            {
                "dataset_urn": d.dataset_urn,
                "system_id": d.system_id,
                "table": f"{d.schema_name}.{d.table_name}",
                "object_type": d.object_type,
                "column_count": d.column_count,
            }
            for d in sorted(
                (datasets_by_urn[m.member_urn] for m in concept.members if m.member_urn in datasets_by_urn),
                key=lambda x: x.dataset_urn,
            )
        ]
    else:
        defs = [
            {
                "field_urn": f.field_urn,
                "system_id": f.system_id,
                "table": f"{f.schema_name}.{f.table_name}",
                "column": f.column_name,
                "raw_type": f.raw_type,
                "canonical_type": f.canonical_type.value,
                "max_length": f.max_length,
                "numeric_precision": f.numeric_precision,
                "numeric_scale": f.numeric_scale,
                "nullable": f.nullable,
                "is_primary_key": f.is_primary_key,
                "is_unique": f.is_unique,
                "enum_values": sorted(f.enum_values),
            }
            for f in sorted(
                (fields_by_urn[m.member_urn] for m in concept.members if m.member_urn in fields_by_urn),
                key=lambda x: x.field_urn,
            )
        ]
    return hashlib.sha256(jcs_dumps_bytes(defs)).hexdigest()[:24]


def _member_pairs(member_urns: list[str]) -> list[tuple[str, str]]:
    ordered = sorted(set(member_urns))
    return [
        canonical_pair(ordered[i], ordered[j])
        for i in range(len(ordered))
        for j in range(i + 1, len(ordered))
    ]


def _evaluate_concept_decision_state(
    concept: ConceptRecord,
    *,
    datasets_by_urn: dict[str, DatasetRecord],
    fields_by_urn: dict[str, FieldRecord],
    conflicts_by_concept: dict[str, list[ConflictRecord]],
    decisions_by_pair: dict[tuple[str, str], list[DecisionRecord]],
) -> tuple[bool, list[str], list[str]]:
    """Apply the hard §2 decided-only rule.

    Returns (is_decided, matched_decision_ids, candidate_reasons).
    """
    reasons: list[str] = []
    if concept.is_boilerplate:
        return False, [], ["boilerplate_excluded"]

    pairs = _member_pairs([m.member_urn for m in concept.members])
    if not pairs:
        return False, [], ["insufficient_members"]

    concept_conflicts = conflicts_by_concept.get(concept.concept_urn, [])
    collision_conflicts = [c for c in concept_conflicts if c.conflict_type == "DECISION_COLLISION"]
    if collision_conflicts:
        reasons.append("open_decision_collision")

    # Valid evidence hashes for this run: deterministic concept hash + any non-collision conflict hashes
    valid_hashes = {compute_concept_evidence_hash(concept, datasets_by_urn, fields_by_urn)}
    for cfl in concept_conflicts:
        if cfl.conflict_type != "DECISION_COLLISION":
            valid_hashes.add(cfl.evidence_hash)

    matched_decision_ids: set[str] = set()
    missing_pair = False
    reopened_pair = False
    stale_hash = False
    different_verdict = False

    for pair in pairs:
        pair_decs = decisions_by_pair.get(pair, [])
        if not pair_decs:
            missing_pair = True
            continue
        active_decs = [d for d in pair_decs if not d.reopened]
        if not active_decs:
            reopened_pair = True
            continue
        if any(d.verdict == DecisionVerdict.DIFFERENT_CONCEPT for d in active_decs):
            different_verdict = True
            continue
        matching_same = [
            d
            for d in active_decs
            if d.verdict == DecisionVerdict.SAME_CONCEPT and d.evidence_hash in valid_hashes
        ]
        if not matching_same:
            stale_hash = True
            continue
        for d in matching_same:
            matched_decision_ids.add(d.decision_id)

    if different_verdict:
        reasons.append("decided_different_concept")
    if reopened_pair:
        reasons.append("decision_reopened")
    if stale_hash:
        reasons.append("evidence_hash_changed")
    if missing_pair:
        reasons.append("undecided_member_pairs")

    if reasons:
        return False, [], sorted(set(reasons))
    return True, sorted(matched_decision_ids), []


def _derive_cardinality(
    src_ds_urn: str,
    tgt_ds_urn: str,
    join_cols: list[str],
    constraints_by_ds: dict[str, list[ConstraintRecord]],
    fields_by_ds: dict[str, list[FieldRecord]],
    sketches_by_field: dict[str, ProfileSketchRecord],
) -> str:
    """Derive link cardinality from keys + profiling sketches, or 'UNKNOWN' when ambiguous."""
    src_unique_cols = {
        f.column_name.lower()
        for f in fields_by_ds.get(src_ds_urn, [])
        if f.is_primary_key or f.is_unique
    }
    tgt_unique_cols = {
        f.column_name.lower()
        for f in fields_by_ds.get(tgt_ds_urn, [])
        if f.is_primary_key or f.is_unique
    }
    for con in constraints_by_ds.get(src_ds_urn, []):
        if con.constraint_type in {"PRIMARY_KEY", "UNIQUE"} and len(con.columns) == 1:
            src_unique_cols.add(con.columns[0].lower())
    for con in constraints_by_ds.get(tgt_ds_urn, []):
        if con.constraint_type in {"PRIMARY_KEY", "UNIQUE"} and len(con.columns) == 1:
            tgt_unique_cols.add(con.columns[0].lower())

    # Check profiling sketch uniqueness (distinct_count == non-null row_count > 0)
    src_fields_map = {f.column_name.lower(): f for f in fields_by_ds.get(src_ds_urn, [])}
    tgt_fields_map = {f.column_name.lower(): f for f in fields_by_ds.get(tgt_ds_urn, [])}

    def _is_unique_by_key_or_sketch(col: str, unique_set: set[str], fmap: dict[str, FieldRecord]) -> bool | None:
        if col in unique_set:
            return True
        fld = fmap.get(col)
        if fld and fld.field_urn in sketches_by_field:
            sk = sketches_by_field[fld.field_urn]
            non_null = sk.row_count - sk.null_count
            if non_null > 0:
                return sk.distinct_count >= non_null
        return None

    # Parse join column pairs ("col_a=col_b" or single FK column)
    src_col: str | None = None
    tgt_col: str | None = None
    if join_cols:
        first = join_cols[0]
        if "=" in first:
            a, b = first.split("=", 1)
            src_col, tgt_col = a.strip().lower(), b.strip().lower()
        else:
            src_col = first.strip().lower()
    if src_col is None:
        # Check FK constraint between src_ds_urn -> tgt_ds_urn
        for con in constraints_by_ds.get(src_ds_urn, []):
            if con.constraint_type == "FOREIGN_KEY" and con.ref_dataset_urn == tgt_ds_urn:
                if con.columns:
                    src_col = con.columns[0].lower()
                if con.ref_columns:
                    tgt_col = con.ref_columns[0].lower()
                break

    if not src_col and not tgt_col:
        return "UNKNOWN"

    src_is_uniq = _is_unique_by_key_or_sketch(src_col, src_unique_cols, src_fields_map) if src_col else None
    tgt_is_uniq = _is_unique_by_key_or_sketch(tgt_col, tgt_unique_cols, tgt_fields_map) if tgt_col else None

    if src_is_uniq is True and tgt_is_uniq is True:
        return "ONE_TO_ONE"
    if src_is_uniq is False and tgt_is_uniq is True:
        return "MANY_TO_ONE"
    if src_is_uniq is True and tgt_is_uniq is False:
        return "ONE_TO_MANY"
    if src_is_uniq is None and tgt_is_uniq is True:
        # FK referencing a PK/unique key without source uniqueness implies MANY_TO_ONE
        return "MANY_TO_ONE"
    if src_is_uniq is False and tgt_is_uniq is False:
        return "MANY_TO_MANY"
    return "UNKNOWN"


_WORKBOOK_HTML_TEMPLATE = Template(
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>G1 Concordance — Ontology Build Pack Mapping Workbook ({{ run_id }})</title>
<style>
  :root {
    --bg: #ffffff; --surface: #f8fafc; --border: #e2e8f0;
    --text: #0f172a; --muted: #475569; --accent: #1d4ed8;
    --ok: #15803d; --warn: #b45309;
  }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         background: var(--bg); color: var(--text); margin: 0; padding: 2rem; line-height: 1.5; }
  header { border-bottom: 2px solid var(--text); padding-bottom: 1rem; margin-bottom: 1.5rem; }
  h1 { margin: 0 0 0.25rem 0; font-size: 1.6rem; }
  h2 { margin-top: 2rem; border-bottom: 1px solid var(--border); padding-bottom: 0.35rem; }
  .meta { color: var(--muted); font-size: 0.875rem; }
  .notice { background: var(--surface); border-left: 4px solid var(--accent); padding: 0.75rem 1rem; margin: 1rem 0; font-size: 0.85rem; }
  table { width: 100%; border-collapse: collapse; margin: 0.75rem 0 1.5rem 0; font-size: 0.84rem; }
  th, td { text-align: left; padding: 0.45rem 0.6rem; border: 1px solid var(--border); vertical-align: top; }
  th { background: var(--surface); font-weight: 600; }
  .badge { display: inline-block; padding: 0.12rem 0.45rem; border-radius: 4px; font-size: 0.74rem; font-weight: 600; }
  .decided { background: #dcfce7; color: var(--ok); }
  .candidate { background: #fef3c7; color: var(--warn); }
  code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.8rem; }
  footer { margin-top: 3rem; padding-top: 1rem; border-top: 1px solid var(--border); color: var(--muted); font-size: 0.8rem; }
</style>
</head>
<body>
<header>
  <h1>G1 Concordance — Ontology Build Pack Mapping Workbook</h1>
  <div class="meta">
    Estate: <strong>{{ estate_name }}</strong> &middot;
    Project: <code>{{ project_id }}</code> &middot;
    Run: <code>{{ run_id }}</code> &middot;
    Exported by: <strong>{{ exported_by }}</strong>
  </div>
</header>

<div class="notice">
  <strong>Claims &amp; Decided-Only Discipline:</strong> {{ field_shape_note }}
  Settled sections contain <strong>decided concepts only</strong>; every undecided, partial, reopened, or colliding concept is isolated in the Candidate section below.
</div>

<h2>1. Decided Objects ({{ objects | length }})</h2>
{% if objects %}
<table>
  <thead><tr><th>Status</th><th>API Name</th><th>Display Name</th><th>Primary Key</th><th>Title Property</th><th>Source Datasets</th><th>Decision Refs</th></tr></thead>
  <tbody>
  {% for o in objects %}
    <tr>
      <td><span class="badge decided">DECIDED</span></td>
      <td><code>{{ o.api_name }}</code></td>
      <td>{{ o.display_name }}</td>
      <td><code>{{ o.primary_key or "-" }}</code></td>
      <td><code>{{ o.title_property or "-" }}</code></td>
      <td>{% for ds in o.source_datasets %}<code>{{ ds.dataset_urn }}</code><br/>{% endfor %}</td>
      <td><code>{{ o.decision_refs | join(", ") }}</code></td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="meta">No decided entity objects for this run. All concepts are listed in Candidates below.</p>
{% endif %}

<h2>2. Decided Properties ({{ properties | length }})</h2>
{% if properties %}
<table>
  <thead><tr><th>Status</th><th>Object</th><th>Property</th><th>Canonical Type</th><th>Value Shape (Aggregates Only)</th><th>Source Columns</th><th>Decision Refs</th></tr></thead>
  <tbody>
  {% for p in properties %}
    <tr>
      <td><span class="badge decided">DECIDED</span></td>
      <td><code>{{ p.object_api_name }}</code></td>
      <td><code>{{ p.api_name }}</code></td>
      <td>{{ p.canonical_type }}</td>
      <td><code>{{ p.value_shape }}</code></td>
      <td>{% for sc in p.source_columns %}<code>{{ sc.field_urn }}</code><br/>{% endfor %}</td>
      <td><code>{{ p.decision_refs | join(", ") }}</code></td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="meta">No decided properties for this run.</p>
{% endif %}

<h2>3. Decided Links ({{ links | length }})</h2>
{% if links %}
<table>
  <thead><tr><th>Status</th><th>Link API Name</th><th>From Object</th><th>To Object</th><th>Cardinality</th><th>Join Properties</th><th>Decision Refs</th></tr></thead>
  <tbody>
  {% for l in links %}
    <tr>
      <td><span class="badge decided">DECIDED</span></td>
      <td><code>{{ l.api_name }}</code></td>
      <td><code>{{ l.from_object }}</code></td>
      <td><code>{{ l.to_object }}</code></td>
      <td><strong>{{ l.cardinality }}</strong></td>
      <td><code>{{ l.join_properties | join(", ") }}</code></td>
      <td><code>{{ (l.from_decision_refs + l.to_decision_refs) | unique | join(", ") }}</code></td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="meta">No decided links connecting two decided objects for this run.</p>
{% endif %}

<h2>4. Candidates — Not Decided ({{ candidate_concepts | length }} Concepts, {{ candidate_links | length }} Links)</h2>
{% if candidate_concepts %}
<table>
  <thead><tr><th>Status</th><th>Tier</th><th>Concept</th><th>Reasons Not Decided</th><th>Open Conflicts</th></tr></thead>
  <tbody>
  {% for c in candidate_concepts %}
    <tr>
      <td><span class="badge candidate">CANDIDATE</span></td>
      <td>{{ c.tier }}</td>
      <td><code>{{ c.name }}</code> (<code>{{ c.concept_urn }}</code>)</td>
      <td><code>{{ c.candidate_reasons | join(", ") }}</code></td>
      <td>{{ c.open_conflicts | length }}</td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="meta">No undecided concepts.</p>
{% endif %}

<footer>
  G1 Concordance v{{ scanner_version }} &middot; G1163RT Security Labs &middot; ops@g1163rt.ai &middot; Apache License 2.0 (as-is)
</footer>
</body>
</html>
"""
)


def export_ontology_build_pack(
    store: GraphStore,
    *,
    project_id: str,
    estate_name: str,
    run_id: str,
    output_path: Path,
    keypair: SigningKeyPair,
    exported_by: str,
    scanner_version: str = "0.1.0",
    coverage_statement_path: Path | None = None,
    as_zip: bool = False,
    renderers: tuple[BuildPackRenderer, ...] = DEFAULT_RENDERERS,
) -> BuildPackExportResult:
    """Build and sign a decided-only Ontology Build Pack strictly from stored run data."""
    clean_actor = exported_by.strip()
    if not clean_actor:
        raise ValueError("Exporting an Ontology Build Pack requires a named human actor.")

    run_rec = store.get_run(run_id)
    if run_rec is None:
        raise ValueError(f"Run '{run_id}' not found in project '{project_id}'.")

    # Read strictly from stored DuckDB data (zero rescanning, zero extractor calls)
    datasets = store.get_datasets(run_id)
    fields = store.get_fields(run_id)
    constraints = store.get_constraints(run_id)
    lineage_edges = store.get_lineage_edges(run_id)
    concepts = store.get_concepts(run_id)
    conflicts = store.get_conflicts(run_id)
    decisions = store.list_decisions()
    sketches = store.get_profile_sketches(run_id)

    datasets_by_urn = {d.dataset_urn: d for d in datasets}
    fields_by_urn = {f.field_urn: f for f in fields}
    fields_by_ds: dict[str, list[FieldRecord]] = defaultdict(list)
    for f in fields:
        fields_by_ds[f.dataset_urn].append(f)
    constraints_by_ds: dict[str, list[ConstraintRecord]] = defaultdict(list)
    for con in constraints:
        constraints_by_ds[con.dataset_urn].append(con)
    sketches_by_field = {s.field_urn: s for s in sketches}

    conflicts_by_concept: dict[str, list[ConflictRecord]] = defaultdict(list)
    for cfl in conflicts:
        conflicts_by_concept[cfl.concept_urn].append(cfl)

    decisions_by_pair: dict[tuple[str, str], list[DecisionRecord]] = defaultdict(list)
    decisions_by_id: dict[str, DecisionRecord] = {}
    for dec in decisions:
        decisions_by_pair[canonical_pair(dec.urn_a, dec.urn_b)].append(dec)
        decisions_by_id[dec.decision_id] = dec

    # ------------------------------------------------------------------
    # 1. Partition Entity Concepts: DECIDED -> objects.json, else -> candidates.json
    # ------------------------------------------------------------------
    decided_objects: list[dict[str, Any]] = []
    candidate_concepts: list[dict[str, Any]] = []
    decided_entity_urn_to_api: dict[str, str] = {}
    decided_entity_urn_to_dec_refs: dict[str, list[str]] = {}
    dataset_urn_to_decided_obj_api: dict[str, str] = {}
    dataset_urn_to_entity_urn: dict[str, str] = {}
    referenced_decision_ids: set[str] = set()

    entity_concepts = [c for c in concepts if c.tier == ConceptTier.ENTITY]
    attr_concepts = [c for c in concepts if c.tier == ConceptTier.ATTRIBUTE]

    used_obj_names: set[str] = set()
    for concept in sorted(entity_concepts, key=lambda c: c.concept_urn):
        is_decided, dec_ids, reasons = _evaluate_concept_decision_state(
            concept,
            datasets_by_urn=datasets_by_urn,
            fields_by_urn=fields_by_urn,
            conflicts_by_concept=conflicts_by_concept,
            decisions_by_pair=decisions_by_pair,
        )
        for m in concept.members:
            dataset_urn_to_entity_urn[m.member_urn] = concept.concept_urn

        if not is_decided:
            candidate_concepts.append(
                {
                    "status": "candidate",
                    "tier": concept.tier.value,
                    "concept_urn": concept.concept_urn,
                    "name": concept.name,
                    "member_count": concept.member_count,
                    "min_pairwise_score": concept.min_pairwise_score,
                    "candidate_reasons": reasons,
                    "members": [m.model_dump(mode="json") for m in concept.members],
                    "open_conflicts": [
                        cfl.model_dump(mode="json")
                        for cfl in conflicts_by_concept.get(concept.concept_urn, [])
                    ],
                }
            )
            continue

        base_api = _to_api_name(concept.name)
        api_name = base_api
        suffix = 2
        while api_name in used_obj_names:
            api_name = f"{base_api}_{suffix}"
            suffix += 1
        used_obj_names.add(api_name)

        source_datasets: list[dict[str, Any]] = []
        key_columns: list[dict[str, Any]] = []
        title_candidates: list[str] = []
        for m in sorted(concept.members, key=lambda x: x.member_urn):
            ds = datasets_by_urn.get(m.member_urn)
            source_datasets.append(
                {
                    "dataset_urn": m.member_urn,
                    "system_id": m.system_id,
                    "schema_name": m.schema_name,
                    "table_name": m.table_name,
                    "owner": ds.owner if ds else None,
                }
            )
            dataset_urn_to_decided_obj_api[m.member_urn] = api_name
            for fld in fields_by_ds.get(m.member_urn, []):
                if fld.is_primary_key:
                    key_columns.append(
                        {
                            "field_urn": fld.field_urn,
                            "system_id": fld.system_id,
                            "column_name": fld.column_name,
                            "canonical_type": fld.canonical_type.value,
                        }
                    )
                if not fld.is_boilerplate and any(
                    tok in fld.column_name.lower() for tok in ("name", "title", "email", "code")
                ):
                    title_candidates.append(_to_api_name(fld.column_name))

        primary_key = _to_api_name(key_columns[0]["column_name"]) if key_columns else "id"
        title_property = sorted(set(title_candidates))[0] if title_candidates else primary_key

        referenced_decision_ids.update(dec_ids)
        decided_entity_urn_to_api[concept.concept_urn] = api_name
        decided_entity_urn_to_dec_refs[concept.concept_urn] = dec_ids
        decided_objects.append(
            {
                "api_name": api_name,
                "display_name": _to_display_name(concept.name),
                "concept_urn": concept.concept_urn,
                "primary_key": primary_key,
                "title_property": title_property,
                "source_datasets": source_datasets,
                "key_columns": sorted(key_columns, key=lambda k: k["field_urn"]),
                "decision_refs": dec_ids,
            }
        )

    # ------------------------------------------------------------------
    # 2. Partition Attribute Concepts: DECIDED (under decided object) -> properties.json
    # ------------------------------------------------------------------
    decided_properties: list[dict[str, Any]] = []
    for concept in sorted(attr_concepts, key=lambda c: c.concept_urn):
        is_decided, dec_ids, reasons = _evaluate_concept_decision_state(
            concept,
            datasets_by_urn=datasets_by_urn,
            fields_by_urn=fields_by_urn,
            conflicts_by_concept=conflicts_by_concept,
            decisions_by_pair=decisions_by_pair,
        )

        # Resolve parent entity object
        parent_obj_api: str | None = None
        if concept.parent_entity_urn and concept.parent_entity_urn in decided_entity_urn_to_api:
            parent_obj_api = decided_entity_urn_to_api[concept.parent_entity_urn]
        else:
            # Check if all member fields belong to datasets in one decided object
            member_obj_apis = {
                dataset_urn_to_decided_obj_api[fields_by_urn[m.member_urn].dataset_urn]
                for m in concept.members
                if m.member_urn in fields_by_urn
                and fields_by_urn[m.member_urn].dataset_urn in dataset_urn_to_decided_obj_api
            }
            if len(member_obj_apis) == 1:
                parent_obj_api = next(iter(member_obj_apis))

        if not is_decided or parent_obj_api is None:
            cand_reasons = list(reasons)
            if is_decided and parent_obj_api is None:
                cand_reasons.append("parent_entity_undecided")
            candidate_concepts.append(
                {
                    "status": "candidate",
                    "tier": concept.tier.value,
                    "concept_urn": concept.concept_urn,
                    "name": concept.name,
                    "parent_entity_urn": concept.parent_entity_urn,
                    "member_count": concept.member_count,
                    "min_pairwise_score": concept.min_pairwise_score,
                    "candidate_reasons": sorted(set(cand_reasons)),
                    "members": [m.model_dump(mode="json") for m in concept.members],
                    "open_conflicts": [
                        cfl.model_dump(mode="json")
                        for cfl in conflicts_by_concept.get(concept.concept_urn, [])
                    ],
                }
            )
            continue

        member_fields = [
            fields_by_urn[m.member_urn]
            for m in sorted(concept.members, key=lambda x: x.member_urn)
            if m.member_urn in fields_by_urn
        ]
        canonical_types = sorted({f.canonical_type.value for f in member_fields})
        canonical_type = canonical_types[0] if canonical_types else "STRING"

        # Aggregate-only value shape from profiling sketches + sanitized enum code sets (NEVER raw records)
        total_rows = 0
        total_nulls = 0
        max_distinct: int | None = None
        profiled_count = 0
        sanitized_enums: set[str] = set()
        for f in member_fields:
            sanitized_enums.update(f.enum_values)
            sk = sketches_by_field.get(f.field_urn)
            if sk:
                profiled_count += 1
                total_rows += sk.row_count
                total_nulls += sk.null_count
                max_distinct = (
                    sk.distinct_count if max_distinct is None else max(max_distinct, sk.distinct_count)
                )

        value_shape: dict[str, Any] = {
            "profiled_member_count": profiled_count,
            "distinct_count": max_distinct,
            "null_rate": round(total_nulls / total_rows, 6) if total_rows > 0 else None,
            "enum_values": sorted(sanitized_enums),
        }

        referenced_decision_ids.update(dec_ids)
        decided_properties.append(
            {
                "api_name": _to_api_name(concept.name),
                "display_name": _to_display_name(concept.name),
                "concept_urn": concept.concept_urn,
                "object_api_name": parent_obj_api,
                "canonical_type": canonical_type,
                "datatype_evidence": [
                    {
                        "field_urn": f.field_urn,
                        "system_id": f.system_id,
                        "raw_type": f.raw_type,
                        "canonical_type": f.canonical_type.value,
                        "max_length": f.max_length,
                        "numeric_precision": f.numeric_precision,
                        "numeric_scale": f.numeric_scale,
                        "nullable": f.nullable,
                    }
                    for f in member_fields
                ],
                "value_shape": value_shape,
                "source_columns": [
                    {
                        "field_urn": f.field_urn,
                        "dataset_urn": f.dataset_urn,
                        "system_id": f.system_id,
                        "schema_name": f.schema_name,
                        "table_name": f.table_name,
                        "column_name": f.column_name,
                    }
                    for f in member_fields
                ],
                "decision_refs": dec_ids,
            }
        )

    # ------------------------------------------------------------------
    # 3. Partition Links from behavior/structural edges: both ends decided -> links.json
    # ------------------------------------------------------------------
    decided_links: list[dict[str, Any]] = []
    candidate_links: list[dict[str, Any]] = []
    grouped_decided_links: dict[tuple[str, str], list[LineageEdge]] = defaultdict(list)

    for edge in sorted(lineage_edges, key=lambda e: e.edge_urn):
        if edge.edge_type not in _LINK_EDGE_TYPES:
            continue
        from_obj = dataset_urn_to_decided_obj_api.get(edge.source_urn)
        to_obj = dataset_urn_to_decided_obj_api.get(edge.target_urn)
        if from_obj and to_obj and from_obj != to_obj:
            grouped_decided_links[(from_obj, to_obj)].append(edge)
        else:
            candidate_links.append(
                {
                    "status": "candidate",
                    "edge_urn": edge.edge_urn,
                    "source_urn": edge.source_urn,
                    "target_urn": edge.target_urn,
                    "edge_type": edge.edge_type,
                    "weight": edge.weight,
                    "from_object_decided": from_obj,
                    "to_object_decided": to_obj,
                    "candidate_reason": (
                        "self_object_edge"
                        if (from_obj and from_obj == to_obj)
                        else "undecided_endpoint_object"
                    ),
                }
            )

    for (from_obj, to_obj), edges in sorted(grouped_decided_links.items()):
        join_props: set[str] = set()
        for e in edges:
            for jc in e.metadata.get("join_columns", []):
                join_props.add(str(jc))
            for col in e.metadata.get("columns", []):
                join_props.add(str(col))

        sample_edge = edges[0]
        cardinality = _derive_cardinality(
            sample_edge.source_urn,
            sample_edge.target_urn,
            sorted(join_props),
            constraints_by_ds,
            fields_by_ds,
            sketches_by_field,
        )
        from_ent_urn = dataset_urn_to_entity_urn.get(sample_edge.source_urn, "")
        to_ent_urn = dataset_urn_to_entity_urn.get(sample_edge.target_urn, "")
        from_dec_refs = decided_entity_urn_to_dec_refs.get(from_ent_urn, [])
        to_dec_refs = decided_entity_urn_to_dec_refs.get(to_ent_urn, [])
        referenced_decision_ids.update(from_dec_refs)
        referenced_decision_ids.update(to_dec_refs)

        decided_links.append(
            {
                "api_name": f"{from_obj}_to_{to_obj}",
                "from_object": from_obj,
                "to_object": to_obj,
                "cardinality": cardinality,
                "join_properties": sorted(join_props),
                "evidence_edges": [
                    {
                        "edge_urn": e.edge_urn,
                        "source_urn": e.source_urn,
                        "target_urn": e.target_urn,
                        "edge_type": e.edge_type,
                        "weight": e.weight,
                    }
                    for e in edges
                ],
                "from_decision_refs": from_dec_refs,
                "to_decision_refs": to_dec_refs,
            }
        )

    # ------------------------------------------------------------------
    # 4. Build decision-register slice (every decision_ref resolves here)
    # ------------------------------------------------------------------
    decision_slice = [
        decisions_by_id[did].model_dump(mode="json")
        for did in sorted(referenced_decision_ids)
        if did in decisions_by_id
    ]

    # ------------------------------------------------------------------
    # 5. Materialize files into staging directory, render §3A vocabularies, sign manifest
    # ------------------------------------------------------------------
    cov_sha256 = (
        _sha256_file(coverage_statement_path)
        if (coverage_statement_path and coverage_statement_path.exists())
        else None
    )

    def _populate_dir(pack_dir: Path) -> tuple[str, list[str]]:
        pack_dir.mkdir(parents=True, exist_ok=True)
        written_files: list[Path] = []

        def _write_json(rel: str, payload: dict[str, Any]) -> Path:
            p = pack_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            written_files.append(p)
            return p

        _write_json(
            "objects.json",
            {
                "schema_version": "1.0.0",
                "run_id": run_id,
                "decided_only_enforced": True,
                "field_shape_note": FIELD_SHAPE_NOTE,
                "objects": decided_objects,
            },
        )
        _write_json(
            "properties.json",
            {
                "schema_version": "1.0.0",
                "run_id": run_id,
                "decided_only_enforced": True,
                "field_shape_note": FIELD_SHAPE_NOTE,
                "properties": decided_properties,
            },
        )
        _write_json(
            "links.json",
            {
                "schema_version": "1.0.0",
                "run_id": run_id,
                "decided_only_enforced": True,
                "field_shape_note": FIELD_SHAPE_NOTE,
                "links": decided_links,
            },
        )
        _write_json(
            "candidates.json",
            {
                "schema_version": "1.0.0",
                "run_id": run_id,
                "status": "candidate",
                "candidate_concepts": candidate_concepts,
                "candidate_links": candidate_links,
            },
        )
        _write_json(
            "decisions.json",
            {
                "schema_version": "1.0.0",
                "run_id": run_id,
                "decisions": decision_slice,
            },
        )

        # Workshop mapping workbook CSV
        csv_path = pack_dir / "mapping_workbook.csv"
        wb_fields = [
            "status",
            "section",
            "api_name",
            "parent_or_from",
            "to_object",
            "canonical_type_or_cardinality",
            "source_urns",
            "decision_refs",
            "notes",
        ]
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=wb_fields)
            w.writeheader()
            for o in decided_objects:
                w.writerow(
                    {
                        "status": "DECIDED",
                        "section": "object",
                        "api_name": o["api_name"],
                        "parent_or_from": o["primary_key"],
                        "to_object": "",
                        "canonical_type_or_cardinality": "ENTITY",
                        "source_urns": ";".join(d["dataset_urn"] for d in o["source_datasets"]),
                        "decision_refs": ";".join(o["decision_refs"]),
                        "notes": "",
                    }
                )
            for p in decided_properties:
                w.writerow(
                    {
                        "status": "DECIDED",
                        "section": "property",
                        "api_name": p["api_name"],
                        "parent_or_from": p["object_api_name"],
                        "to_object": "",
                        "canonical_type_or_cardinality": p["canonical_type"],
                        "source_urns": ";".join(c["field_urn"] for c in p["source_columns"]),
                        "decision_refs": ";".join(p["decision_refs"]),
                        "notes": "",
                    }
                )
            for lnk in decided_links:
                w.writerow(
                    {
                        "status": "DECIDED",
                        "section": "link",
                        "api_name": lnk["api_name"],
                        "parent_or_from": lnk["from_object"],
                        "to_object": lnk["to_object"],
                        "canonical_type_or_cardinality": lnk["cardinality"],
                        "source_urns": ";".join(e["edge_urn"] for e in lnk["evidence_edges"]),
                        "decision_refs": ";".join(
                            sorted(set(lnk["from_decision_refs"]) | set(lnk["to_decision_refs"]))
                        ),
                        "notes": "",
                    }
                )
            for cc in candidate_concepts:
                w.writerow(
                    {
                        "status": "CANDIDATE",
                        "section": cc["tier"],
                        "api_name": cc["name"],
                        "parent_or_from": cc.get("parent_entity_urn") or "",
                        "to_object": "",
                        "canonical_type_or_cardinality": "",
                        "source_urns": ";".join(m["member_urn"] for m in cc["members"]),
                        "decision_refs": "",
                        "notes": ",".join(cc["candidate_reasons"]),
                    }
                )
        written_files.append(csv_path)

        # Workshop mapping workbook HTML (offline Light Mode)
        html_path = pack_dir / "mapping_workbook.html"
        html_path.write_text(
            _WORKBOOK_HTML_TEMPLATE.render(
                run_id=run_id,
                project_id=project_id,
                estate_name=estate_name,
                exported_by=clean_actor,
                scanner_version=scanner_version,
                field_shape_note=FIELD_SHAPE_NOTE,
                objects=decided_objects,
                properties=decided_properties,
                links=decided_links,
                candidate_concepts=candidate_concepts,
                candidate_links=candidate_links,
            ),
            encoding="utf-8",
        )
        written_files.append(html_path)

        # §3A Pluggable Vocabulary Renderings (strictly over decided canonical pack)
        canonical_pack = CanonicalBuildPack(
            run_id=run_id,
            project_id=project_id,
            estate_name=estate_name,
            objects=decided_objects,
            properties=decided_properties,
            links=decided_links,
            decisions=decision_slice,
        )
        renderings_meta: list[dict[str, Any]] = []
        renderer_ids: list[str] = []
        for renderer in renderers:
            r_dir = pack_dir / "renderings" / renderer.renderer_id
            r_files = renderer.render(canonical_pack, r_dir)
            written_files.extend(r_files)
            rel_paths = sorted(p.relative_to(pack_dir).as_posix() for p in r_files)
            renderings_meta.append(
                {
                    "renderer_id": renderer.renderer_id,
                    "vocabulary_label": renderer.vocabulary_label,
                    "files": rel_paths,
                }
            )
            renderer_ids.append(renderer.renderer_id)

        # Hash every file in the pack (canonical + all renderings)
        file_hashes: dict[str, str] = {}
        for fpath in sorted(written_files, key=lambda p: p.relative_to(pack_dir).as_posix()):
            rel = fpath.relative_to(pack_dir).as_posix()
            file_hashes[rel] = _sha256_file(fpath)

        manifest_payload: dict[str, Any] = {
            "run_id": run_id,
            "project_id": project_id,
            "estate_name": estate_name,
            "exported_at": utc_now_iso(),
            "exported_by": clean_actor,
            "scanner_version": scanner_version,
            "coverage_statement_sha256": cov_sha256,
            "decided_only_enforced": True,
            "field_shape_note": FIELD_SHAPE_NOTE,
            "files": file_hashes,
            "renderings": renderings_meta,
        }
        sig_block = sign_canonical_payload(manifest_payload, keypair)
        manifest_envelope = {
            "schema_version": "1.1.0" if sig_block.mldsa65_signature_b64 else "1.0.0",
            "manifest": manifest_payload,
            "signature": sig_block.model_dump(mode="json"),
        }
        validate_against_schema(manifest_envelope, "ontology_build_pack_manifest.v1.json")

        manifest_path = pack_dir / "manifest.json"
        manifest_text = json.dumps(manifest_envelope, indent=2, sort_keys=True) + "\n"
        manifest_path.write_text(manifest_text, encoding="utf-8")
        return _sha256_bytes(manifest_text.encode("utf-8")), renderer_ids

    if as_zip:
        out_zip = output_path if output_path.suffix.lower() == ".zip" else output_path.with_suffix(".zip")
        out_zip.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="g1c_build_pack_") as tmp:
            stage_dir = Path(tmp) / "pack"
            manifest_sha, renderer_ids = _populate_dir(stage_dir)
            with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for item in sorted(stage_dir.rglob("*")):
                    if item.is_file():
                        zf.write(item, arcname=item.relative_to(stage_dir).as_posix())
        final_path = out_zip
    else:
        manifest_sha, renderer_ids = _populate_dir(output_path)
        final_path = output_path

    return BuildPackExportResult(
        output_path=final_path,
        as_zip=as_zip,
        run_id=run_id,
        manifest_sha256=manifest_sha,
        decided_objects=len(decided_objects),
        decided_properties=len(decided_properties),
        decided_links=len(decided_links),
        candidate_concepts=len(candidate_concepts),
        candidate_links=len(candidate_links),
        decisions_included=len(decision_slice),
        renderings=renderer_ids,
    )


def verify_build_pack(
    pack_path: Path | str,
    *,
    trusted_fingerprint: str | None = None,
) -> BuildPackVerificationResult:
    """Verify an Ontology Build Pack folder or .zip: Ed25519/JCS signature + every file hash."""
    target = Path(pack_path)
    if not target.exists():
        return BuildPackVerificationResult(
            valid=False,
            signature_valid=False,
            fingerprint="",
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            files_verified=0,
            reason=f"Build pack not found: {target}",
        )

    actual_files: dict[str, bytes] = {}
    if target.is_file() and target.suffix.lower() == ".zip":
        with zipfile.ZipFile(target, "r") as zf:
            for info in zf.infolist():
                if not info.is_dir():
                    actual_files[info.filename.replace("\\", "/")] = zf.read(info.filename)
    elif target.is_dir():
        for item in sorted(target.rglob("*")):
            if item.is_file():
                rel = item.relative_to(target).as_posix()
                actual_files[rel] = item.read_bytes()
    else:
        return BuildPackVerificationResult(
            valid=False,
            signature_valid=False,
            fingerprint="",
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            files_verified=0,
            reason=f"Unsupported build pack path (expected directory or .zip): {target}",
        )

    if "manifest.json" not in actual_files:
        return BuildPackVerificationResult(
            valid=False,
            signature_valid=False,
            fingerprint="",
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            files_verified=0,
            missing_files=["manifest.json"],
            reason="Missing manifest.json in build pack",
        )

    try:
        manifest_doc = json.loads(actual_files["manifest.json"].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return BuildPackVerificationResult(
            valid=False,
            signature_valid=False,
            fingerprint="",
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            files_verified=0,
            reason=f"Invalid manifest.json: {exc}",
        )

    sig_res = verify_canonical_envelope(
        manifest_doc,
        payload_key="manifest",
        trusted_fingerprint=trusted_fingerprint,
    )
    if not sig_res.valid:
        return BuildPackVerificationResult(
            valid=False,
            signature_valid=False,
            fingerprint=sig_res.fingerprint,
            trusted_fingerprint_matched=sig_res.trusted_fingerprint_matched,
            files_verified=0,
            reason=sig_res.reason,
            signature_status=sig_res.signature_status,
            dual_verified=sig_res.dual_verified,
            ed25519_valid=sig_res.ed25519_valid,
            mldsa65_valid=sig_res.mldsa65_valid,
            mldsa65_fingerprint=sig_res.mldsa65_fingerprint,
            verified_algorithms=sig_res.verified_algorithms,
        )

    declared_files: dict[str, str] = dict(manifest_doc["manifest"].get("files", {}))
    missing: list[str] = []
    mismatched: list[str] = []
    verified_count = 0

    for rel, expected_sha in sorted(declared_files.items()):
        if rel not in actual_files:
            missing.append(rel)
            continue
        actual_sha = _sha256_bytes(actual_files[rel])
        if actual_sha != expected_sha:
            mismatched.append(rel)
        else:
            verified_count += 1

    unlisted = sorted(
        rel for rel in actual_files.keys() if rel != "manifest.json" and rel not in declared_files
    )

    if missing or mismatched or unlisted:
        parts = []
        if missing:
            parts.append(f"missing={missing}")
        if mismatched:
            parts.append(f"tampered={mismatched}")
        if unlisted:
            parts.append(f"unlisted={unlisted}")
        return BuildPackVerificationResult(
            valid=False,
            signature_valid=True,
            fingerprint=sig_res.fingerprint,
            trusted_fingerprint_matched=sig_res.trusted_fingerprint_matched,
            files_verified=verified_count,
            mismatched_files=mismatched,
            missing_files=missing,
            unlisted_files=unlisted,
            reason="Build pack file integrity check failed: " + "; ".join(parts),
            signature_status=sig_res.signature_status,
            dual_verified=sig_res.dual_verified,
            ed25519_valid=sig_res.ed25519_valid,
            mldsa65_valid=sig_res.mldsa65_valid,
            mldsa65_fingerprint=sig_res.mldsa65_fingerprint,
            verified_algorithms=sig_res.verified_algorithms,
        )

    return BuildPackVerificationResult(
        valid=True,
        signature_valid=True,
        fingerprint=sig_res.fingerprint,
        trusted_fingerprint_matched=sig_res.trusted_fingerprint_matched,
        files_verified=verified_count,
        reason=(
            f"Verified {sig_res.signature_status} RFC 8785 JCS manifest signature and all "
            f"{verified_count} file SHA-256 hashes (including renderings)"
        ),
        signature_status=sig_res.signature_status,
        dual_verified=sig_res.dual_verified,
        ed25519_valid=sig_res.ed25519_valid,
        mldsa65_valid=sig_res.mldsa65_valid,
        mldsa65_fingerprint=sig_res.mldsa65_fingerprint,
        verified_algorithms=sig_res.verified_algorithms,
    )
