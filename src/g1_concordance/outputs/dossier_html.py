"""Self-contained Light-Mode HTML Reconciliation Dossier renderer (offline-safe)."""

from __future__ import annotations

from pathlib import Path

from jinja2 import Template

from g1_concordance.models import (
    ConceptRecord,
    ConflictRecord,
    DatasetRecord,
    FieldRecord,
    RunProvenance,
    SignedCoverageStatement,
)

_DOSSIER_HTML_TEMPLATE = Template(
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>G1 Concordance — Reconciliation Dossier ({{ provenance.run_id }})</title>
<style>
  :root {
    --bg: #ffffff; --surface: #f8fafc; --border: #e2e8f0;
    --text: #0f172a; --muted: #475569; --accent: #1d4ed8;
    --warn: #b45309; --danger: #b91c1c; --ok: #15803d;
  }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         background: var(--bg); color: var(--text); margin: 0; padding: 2rem; line-height: 1.5; }
  header { border-bottom: 2px solid var(--text); padding-bottom: 1rem; margin-bottom: 1.5rem; }
  h1 { margin: 0 0 0.25rem 0; font-size: 1.75rem; }
  h2 { margin-top: 2rem; border-bottom: 1px solid var(--border); padding-bottom: 0.35rem; }
  .meta { color: var(--muted); font-size: 0.875rem; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 1rem; margin: 1rem 0 2rem 0; }
  .card { background: var(--surface); border: 1px solid var(--border); border-radius: 6px; padding: 0.9rem 1rem; }
  .card .label { font-size: 0.75rem; text-transform: uppercase; color: var(--muted); letter-spacing: 0.04em; }
  .card .value { font-size: 1.5rem; font-weight: 700; margin-top: 0.2rem; }
  table { width: 100%; border-collapse: collapse; margin: 0.75rem 0 1.5rem 0; font-size: 0.875rem; }
  th, td { text-align: left; padding: 0.5rem 0.65rem; border: 1px solid var(--border); vertical-align: top; }
  th { background: var(--surface); font-weight: 600; }
  .badge { display: inline-block; padding: 0.12rem 0.45rem; border-radius: 4px; font-size: 0.75rem; font-weight: 600; }
  .badge-entity { background: #dbeafe; color: #1e40af; }
  .badge-attribute { background: #ede9fe; color: #5b21b6; }
  .badge-ai { background: #fef3c7; color: #92400e; }
  .badge-reduced { background: #f1f5f9; color: #334155; }
  .badge-conflict { background: #fee2e2; color: #991b1b; }
  .notice { background: #f8fafc; border-left: 4px solid var(--accent); padding: 0.75rem 1rem; margin: 1rem 0; font-size: 0.875rem; }
  code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.82rem; }
  footer { margin-top: 3rem; padding-top: 1rem; border-top: 1px solid var(--border); color: var(--muted); font-size: 0.8rem; }
</style>
</head>
<body>
<header>
  <h1>G1 Concordance — Reconciliation Dossier</h1>
  <div class="meta">
    Run ID: <code>{{ provenance.run_id }}</code> &middot;
    Scanner: <code>v{{ provenance.scanner_version }}</code> &middot;
    Config Hash: <code>{{ provenance.config_hash[:16] }}</code> &middot;
    Mode: <strong>{% if provenance.ai_enabled %}AI-Assisted ({{ provenance.ai_provider }} / {{ provenance.ai_model }}){% else %}Deterministic No-AI (reduced-signal){% endif %}</strong>
  </div>
</header>

<div class="notice">
  <strong>Claims Discipline:</strong> This dossier presents evidence-bearing match scores and structural conflicts from declared metadata catalogs only.
  G1 Concordance does not read business records by default, does not merge or cleanse data, does not generate an ontology, and issues no readiness score.
  Treat this document as sensitive estate metadata.
</div>

<div class="grid">
  <div class="card"><div class="label">Systems Scanned</div><div class="value">{{ scanned_count }} / {{ total_systems }}</div></div>
  <div class="card"><div class="label">Candidate Concepts</div><div class="value">{{ concepts | length }}</div></div>
  <div class="card"><div class="label">Decision Queue Conflicts</div><div class="value">{{ conflicts | length }}</div></div>
  <div class="card"><div class="label">Orphan Tables</div><div class="value">{{ orphan_datasets | length }}</div></div>
  <div class="card"><div class="label">Orphan Columns</div><div class="value">{{ orphan_fields | length }}</div></div>
  <div class="card"><div class="label">Single-Occurrence</div><div class="value">{{ single_occurrence_findings | length }}</div></div>
  <div class="card"><div class="label">Boilerplate Columns</div><div class="value">{{ boilerplate_fields | length }}</div></div>
</div>

<h2>1. Coverage Summary</h2>
<p class="meta">
  Signature Mode: <strong>{% if coverage.signature.mldsa65_key_fingerprint %}dual-signed (Ed25519 + ML-DSA-65){% else %}single-signed (Ed25519){% endif %}</strong> &middot;
  Ed25519 Fingerprint (RFC 8785 JCS): <code>{{ coverage.signature.key_fingerprint }}</code>{% if coverage.signature.mldsa65_key_fingerprint %}<br/>
  ML-DSA-65 (FIPS 204) Fingerprint: <code>{{ coverage.signature.mldsa65_key_fingerprint }}</code>{% endif %}
</p>
<table>
  <thead>
    <tr><th>System ID</th><th>Logical System</th><th>Environment</th><th>State</th><th>Read-Only Verified</th><th>Tables</th><th>Columns</th><th>Notes / Error</th></tr>
  </thead>
  <tbody>
  {% for s in coverage.statement.systems %}
    <tr>
      <td><code>{{ s.system_id }}</code></td>
      <td>{{ s.logical_system }}</td>
      <td>{{ s.environment }}</td>
      <td><strong>{{ s.state.value }}</strong></td>
      <td>{% if s.read_only_verified is sameas true %}Yes{% elif s.read_only_verified is sameas false %}Refused{% else %}N/A{% endif %}{% if s.read_only_override_by %} (Override: {{ s.read_only_override_by }}){% endif %}</td>
      <td>{{ s.tables_extracted }}</td>
      <td>{{ s.columns_extracted }}</td>
      <td>{{ s.error or "" }}</td>
    </tr>
  {% endfor %}
  </tbody>
</table>

<h2>2. Decision Queue (Ordered by Structural Blast Radius)</h2>
{% if conflicts %}
<table>
  <thead>
    <tr><th>Blast Radius</th><th>Conflict ID</th><th>Concept</th><th>Type</th><th>Owner</th><th>Decision Question</th></tr>
  </thead>
  <tbody>
  {% for c in conflicts %}
    <tr>
      <td><strong>{{ c.blast_radius }}</strong></td>
      <td><code>{{ c.conflict_id }}</code></td>
      <td>{{ c.concept_name }}</td>
      <td><span class="badge badge-conflict">{{ c.conflict_type }}</span></td>
      <td>{{ c.owner or "Unassigned" }}</td>
      <td>{{ c.question }}{% if c.question_ai_generated %} <span class="badge badge-ai">AI-generated ({{ c.question_ai_provider }}/{{ c.question_ai_model }})</span>{% endif %}</td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="meta">No structural conflicts detected across matched concepts.</p>
{% endif %}

<h2>3. Candidate Concepts &amp; Evidence</h2>
{% for concept in concepts %}
  <h3>
    {{ concept.name }}
    <span class="badge badge-{{ concept.tier.value }}">{{ concept.tier.value | upper }}</span>
    {% if concept.reduced_signal %}<span class="badge badge-reduced">reduced-signal</span>{% endif %}
  </h3>
  <p class="meta">
    URN: <code>{{ concept.concept_urn }}</code> &middot;
    Cohesion floor (min pairwise): <strong>{{ "%.3f"|format(concept.min_pairwise_score) }}</strong> &middot;
    Avg pairwise: <strong>{{ "%.3f"|format(concept.avg_pairwise_score) }}</strong>
  </p>
  {% if concept.definition %}
    <p>{{ concept.definition }} {% if concept.definition_ai_generated %}<span class="badge badge-ai">AI-generated ({{ concept.definition_ai_provider }}/{{ concept.definition_ai_model }})</span>{% endif %}</p>
  {% endif %}
  <table>
    <thead><tr><th>System</th><th>Schema</th><th>Table</th><th>Column</th><th>Canonical Type</th><th>Member URN</th></tr></thead>
    <tbody>
    {% for m in concept.members %}
      <tr>
        <td><code>{{ m.system_id }}</code></td>
        <td>{{ m.schema_name }}</td>
        <td>{{ m.table_name }}</td>
        <td>{{ m.column_name or "-" }}</td>
        <td>{{ m.canonical_type or "-" }}</td>
        <td><code>{{ m.member_urn }}</code></td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
{% endfor %}

<h2>4. Named Orphan Report (Unmatched Tables &amp; Columns)</h2>
<p class="meta">Systems nobody integrates and data nobody owns are a finding, not an omission.</p>
<h3>Orphan Tables ({{ orphan_datasets | length }})</h3>
{% if orphan_datasets %}
<table>
  <thead><tr><th>System</th><th>Schema</th><th>Table</th><th>Owner</th><th>Columns</th></tr></thead>
  <tbody>
  {% for d in orphan_datasets[:500] %}
    <tr><td><code>{{ d.system_id }}</code></td><td>{{ d.schema_name }}</td><td>{{ d.table_name }}</td><td>{{ d.owner or "Unassigned" }}</td><td>{{ d.column_count }}</td></tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="meta">No orphan tables.</p>
{% endif %}

<h3>Orphan Columns ({{ orphan_fields | length }})</h3>
{% if orphan_fields %}
<table>
  <thead><tr><th>System</th><th>Table</th><th>Column</th><th>Canonical Type</th></tr></thead>
  <tbody>
  {% for f in orphan_fields[:500] %}
    <tr><td><code>{{ f.system_id }}</code></td><td>{{ f.schema_name }}.{{ f.table_name }}</td><td>{{ f.column_name }}</td><td>{{ f.canonical_type.value }}</td></tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="meta">No orphan columns.</p>
{% endif %}

<h2>5. Single-Occurrence Watchlist (<code>present-once / drift-cannot-be-assessed</code>)</h2>
{% if single_occurrence_findings %}
<p class="meta">Tables and non-boilerplate columns whose normalized name token occurs in exactly one place in the scanned estate ({{ single_occurrence_findings | length }} finding(s)).</p>
<table>
  <thead><tr><th>Kind</th><th>Token</th><th>Location</th><th>Status</th></tr></thead>
  <tbody>
  {% for item in single_occurrence_findings[:500] %}
    <tr><td>{{ item.kind }}</td><td><code>{{ item.token }}</code></td><td><code>{{ item.location }}</code></td><td>{{ item.status }}</td></tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="meta">No single-occurrence findings.</p>
{% endif %}

<h2>6. Boilerplate Columns (Classified &amp; Excluded from Business-Concept Clustering)</h2>
<p class="meta">Total boilerplate structural/audit columns classified and excluded: <strong>{{ boilerplate_fields | length }}</strong>.</p>

<footer>
  G1 Concordance v{{ provenance.scanner_version }} &middot; G1163RT Security Labs &middot; ops@g1163rt.ai &middot; Apache License 2.0 (as-is)
</footer>
</body>
</html>
"""
)


def render_dossier_html(
    output_path: Path,
    *,
    provenance: RunProvenance,
    coverage: SignedCoverageStatement,
    concepts: list[ConceptRecord],
    conflicts: list[ConflictRecord],
    orphan_datasets: list[DatasetRecord],
    orphan_fields: list[FieldRecord],
    boilerplate_fields: list[FieldRecord],
    single_occurrence_findings: list[dict[str, object]] | None = None,
) -> Path:
    """Render the self-contained HTML reconciliation dossier."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    scanned_count = sum(1 for s in coverage.statement.systems if s.state.value == "scanned")
    html = _DOSSIER_HTML_TEMPLATE.render(
        provenance=provenance,
        coverage=coverage,
        scanned_count=scanned_count,
        total_systems=len(coverage.statement.systems),
        concepts=concepts,
        conflicts=conflicts,
        orphan_datasets=orphan_datasets,
        orphan_fields=orphan_fields,
        boilerplate_fields=boilerplate_fields,
        single_occurrence_findings=single_occurrence_findings or [],
    )
    output_path.write_text(html, encoding="utf-8")
    return output_path
