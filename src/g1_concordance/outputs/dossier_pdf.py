"""Pure-Python ReportLab PDF generation for Reconciliation Dossier and Coverage Statement.

No native HTML->PDF rendering stack (no WeasyPrint/GTK, no Chromium) is used,
keeping both the PyPI wheel and Docker image portable and lightweight.
"""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from g1_concordance.models import (
    ConceptRecord,
    ConflictRecord,
    DatasetRecord,
    FieldRecord,
    RunProvenance,
    SignedCoverageStatement,
)


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle(
            "G1Title",
            parent=base["Heading1"],
            fontSize=16,
            leading=20,
            textColor=colors.HexColor("#0f172a"),
            spaceAfter=6,
        ),
        "h2": ParagraphStyle(
            "G1H2",
            parent=base["Heading2"],
            fontSize=12,
            leading=15,
            textColor=colors.HexColor("#1e3a8a"),
            spaceBefore=12,
            spaceAfter=6,
        ),
        "body": ParagraphStyle(
            "G1Body",
            parent=base["BodyText"],
            fontSize=9,
            leading=12,
            textColor=colors.HexColor("#1e293b"),
        ),
        "small": ParagraphStyle(
            "G1Small",
            parent=base["BodyText"],
            fontSize=7.5,
            leading=10,
            textColor=colors.HexColor("#475569"),
        ),
    }


def _styled_table(rows: list[list[object]], col_widths: list[float] | None = None) -> Table:
    tbl = Table(rows, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return tbl


def render_dossier_pdf(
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
    """Render the Reconciliation Dossier (including Orphan Report) as pure-Python PDF."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    st = _styles()
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.6 * inch,
        bottomMargin=0.6 * inch,
        title=f"G1 Concordance Reconciliation Dossier - {provenance.run_id}",
        author="G1163RT Security Labs",
    )
    story: list[object] = []

    story.append(Paragraph("G1 Concordance — Reconciliation Dossier", st["title"]))
    mode = (
        f"AI-Assisted ({provenance.ai_provider} / {provenance.ai_model})"
        if provenance.ai_enabled
        else "Deterministic No-AI (reduced-signal)"
    )
    story.append(
        Paragraph(
            escape(
                f"Run ID: {provenance.run_id} | Scanner: v{provenance.scanner_version} | "
                f"Config Hash: {provenance.config_hash[:16]} | Mode: {mode}"
            ),
            st["small"],
        )
    )
    story.append(Spacer(1, 6))
    story.append(
        Paragraph(
            "Claims Discipline: Evidence-bearing metadata match scores and structural conflicts only. "
            "Does not read business records by default, merge/cleanse data, generate an ontology, or issue readiness scores.",
            st["small"],
        )
    )
    story.append(Spacer(1, 8))

    # Summary KPIs
    scanned = sum(1 for s in coverage.statement.systems if s.state.value == "scanned")
    summary_rows = [
        ["Metric", "Count"],
        ["Systems Scanned / Declared", f"{scanned} / {len(coverage.statement.systems)}"],
        ["Candidate Concepts (Entity + Attribute)", str(len(concepts))],
        ["Conflicts in Decision Queue", str(len(conflicts))],
        ["Orphan Tables (Unmatched)", str(len(orphan_datasets))],
        ["Orphan Columns (Unmatched)", str(len(orphan_fields))],
        ["Boilerplate Columns (Excluded from Business Clustering)", str(len(boilerplate_fields))],
    ]
    story.append(_styled_table(summary_rows, col_widths=[4.8 * inch, 2.4 * inch]))

    # Conflicts section
    story.append(Paragraph("1. Decision Queue (Ordered by Structural Blast Radius)", st["h2"]))
    if conflicts:
        cfl_rows: list[list[object]] = [["Blast", "Concept", "Type", "Owner", "Question"]]
        for c in conflicts[:100]:
            cfl_rows.append(
                [
                    str(c.blast_radius),
                    Paragraph(escape(c.concept_name), st["small"]),
                    Paragraph(escape(c.conflict_type), st["small"]),
                    Paragraph(escape(c.owner or "Unassigned"), st["small"]),
                    Paragraph(escape(c.question), st["small"]),
                ]
            )
        story.append(
            _styled_table(
                cfl_rows,
                col_widths=[0.55 * inch, 1.15 * inch, 1.25 * inch, 0.95 * inch, 3.3 * inch],
            )
        )
    else:
        story.append(Paragraph("No structural conflicts detected.", st["body"]))

    # Concepts section
    story.append(Paragraph("2. Candidate Concepts & Evidence", st["h2"]))
    if concepts:
        con_rows: list[list[object]] = [["Concept", "Tier", "Members", "Min Cohesion", "Reduced Signal"]]
        for c in concepts[:200]:
            con_rows.append(
                [
                    Paragraph(escape(c.name), st["small"]),
                    c.tier.value,
                    str(c.member_count),
                    f"{c.min_pairwise_score:.3f}",
                    "Yes" if c.reduced_signal else "No",
                ]
            )
        story.append(
            _styled_table(
                con_rows,
                col_widths=[2.4 * inch, 1.0 * inch, 1.0 * inch, 1.4 * inch, 1.4 * inch],
            )
        )
    else:
        story.append(Paragraph("No multi-member concepts detected.", st["body"]))

    # Named Orphan Report
    story.append(Paragraph("3. Named Orphan Report (Unmatched Tables & Columns)", st["h2"]))
    story.append(
        Paragraph(
            f"Orphan Tables: {len(orphan_datasets)} | Orphan Columns: {len(orphan_fields)}. "
            "Systems nobody integrates and data nobody owns are a finding, not an omission.",
            st["small"],
        )
    )
    if orphan_datasets:
        orp_rows: list[list[object]] = [["System", "Schema.Table", "Owner", "Columns"]]
        for d in orphan_datasets[:100]:
            orp_rows.append(
                [
                    escape(d.system_id),
                    Paragraph(escape(f"{d.schema_name}.{d.table_name}"), st["small"]),
                    escape(d.owner or "Unassigned"),
                    str(d.column_count),
                ]
            )
        story.append(
            _styled_table(
                orp_rows, col_widths=[1.5 * inch, 3.2 * inch, 1.5 * inch, 1.0 * inch]
            )
        )

    so_findings = single_occurrence_findings or []
    story.append(
        Paragraph("5. Single-Occurrence Watchlist (present-once / drift-cannot-be-assessed)", st["h2"])
    )
    story.append(
        Paragraph(
            f"Single-occurrence tables and non-boilerplate columns: {len(so_findings)}. "
            "Each finding is labeled present-once / drift-cannot-be-assessed.",
            st["small"],
        )
    )
    if so_findings:
        so_rows: list[list[object]] = [["Kind", "Token", "Location", "Status"]]
        for item in so_findings[:100]:
            so_rows.append(
                [
                    escape(str(item.get("kind", ""))),
                    Paragraph(escape(str(item.get("token", ""))), st["small"]),
                    Paragraph(escape(str(item.get("location", ""))), st["small"]),
                    Paragraph(escape(str(item.get("status", ""))), st["small"]),
                ]
            )
        story.append(
            _styled_table(
                so_rows, col_widths=[0.8 * inch, 1.4 * inch, 3.0 * inch, 2.0 * inch]
            )
        )

    story.append(Spacer(1, 14))
    story.append(
        Paragraph(
            "G1163RT Security Labs · ops@g1163rt.ai · Apache License 2.0 (as-is)",
            st["small"],
        )
    )
    doc.build(story)
    return output_path


def render_coverage_statement_pdf(
    output_path: Path, signed: SignedCoverageStatement
) -> Path:
    """Render a signed Coverage Statement as a pure-Python ReportLab PDF."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    st = _styles()
    stmt = signed.statement
    sig = signed.signature
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.6 * inch,
        bottomMargin=0.6 * inch,
        title=f"G1 Concordance Coverage Statement - {stmt.run_provenance.run_id}",
        author="G1163RT Security Labs",
    )
    story: list[object] = []

    story.append(Paragraph("G1 Concordance — Signed Coverage Statement", st["title"]))
    story.append(
        Paragraph(
            escape(
                f"Project: {stmt.project_id} | Environment Class: {stmt.environment_class} | "
                f"Run ID: {stmt.run_provenance.run_id} | Scanner: v{stmt.run_provenance.scanner_version}"
            ),
            st["small"],
        )
    )
    story.append(Spacer(1, 6))
    story.append(
        Paragraph(
            escape(
                f"Signature: {sig.algorithm} over {sig.canonicalization} | "
                f"Ed25519 Fingerprint: {sig.key_fingerprint}"
                + (
                    f" | ML-DSA-65 Fingerprint: {sig.mldsa65_key_fingerprint}"
                    if sig.mldsa65_key_fingerprint
                    else ""
                )
            ),
            st["body"],
        )
    )
    story.append(
        Paragraph(
            "Cryptographic Claim: The embedded public key makes the JSON statement tamper-evident "
            "(verifies against that key) and identity-authenticated only for a verifier who already "
            "trusts the fingerprint above.",
            st["small"],
        )
    )
    story.append(Spacer(1, 10))

    story.append(Paragraph("Declared Systems & Coverage States", st["h2"]))
    sys_rows: list[list[object]] = [
        ["System", "Logical", "Env", "State", "RO Verified", "Tables", "Cols", "Notes"]
    ]
    for s in stmt.systems:
        ro_str = "Yes" if s.read_only_verified is True else ("Refused" if s.read_only_verified is False else "N/A")
        if s.read_only_override_by:
            ro_str += f" (Override: {s.read_only_override_by})"
        sys_rows.append(
            [
                Paragraph(escape(s.system_id), st["small"]),
                Paragraph(escape(s.logical_system), st["small"]),
                s.environment,
                Paragraph(escape(s.state.value), st["small"]),
                Paragraph(escape(ro_str), st["small"]),
                str(s.tables_extracted),
                str(s.columns_extracted),
                Paragraph(escape(s.error or ""), st["small"]),
            ]
        )
    story.append(
        _styled_table(
            sys_rows,
            col_widths=[
                0.9 * inch,
                0.85 * inch,
                0.65 * inch,
                1.1 * inch,
                0.95 * inch,
                0.5 * inch,
                0.5 * inch,
                1.75 * inch,
            ],
        )
    )

    if stmt.environment_copies:
        story.append(Paragraph("Environment Copies (Reported as Copies, Never Conflicts)", st["h2"]))
        copy_rows: list[list[object]] = [["Logical System", "Primary System", "Copy System", "Copy Env"]]
        for cp in stmt.environment_copies:
            copy_rows.append(
                [cp.logical_system, cp.primary_system_id, cp.copy_system_id, cp.copy_environment]
            )
        story.append(_styled_table(copy_rows, col_widths=[1.8 * inch, 1.8 * inch, 1.8 * inch, 1.8 * inch]))

    story.append(Spacer(1, 14))
    story.append(
        Paragraph(
            "G1163RT Security Labs · ops@g1163rt.ai · Apache License 2.0 (as-is)",
            st["small"],
        )
    )
    doc.build(story)
    return output_path
