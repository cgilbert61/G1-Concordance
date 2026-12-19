"""Versioned outputs package."""

from g1_concordance.outputs.dossier_html import render_dossier_html
from g1_concordance.outputs.dossier_pdf import (
    render_coverage_statement_pdf,
    render_dossier_pdf,
)
from g1_concordance.outputs.exports import (
    build_cross_reference_doc,
    build_decision_queue_doc,
    validate_against_schema,
    write_cross_reference_files,
    write_decision_queue_files,
    write_signed_coverage_statement,
)

__all__ = [
    "build_cross_reference_doc",
    "build_decision_queue_doc",
    "render_coverage_statement_pdf",
    "render_dossier_html",
    "render_dossier_pdf",
    "validate_against_schema",
    "write_cross_reference_files",
    "write_decision_queue_files",
    "write_signed_coverage_statement",
]
