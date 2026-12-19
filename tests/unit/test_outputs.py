"""Unit tests for M6: versioned outputs, HTML/ReportLab PDF dossier, and signed coverage."""

from __future__ import annotations

import json
from pathlib import Path

from g1_concordance.matching import run_matching_pipeline
from g1_concordance.models import (
    CanonicalType,
    CoverageState,
    CoverageStatementPayload,
    DatasetRecord,
    FieldRecord,
    MatchingConfig,
    RunProvenance,
    SystemCoverageEntry,
    urn_dataset,
    urn_field,
)
from g1_concordance.outputs import (
    build_cross_reference_doc,
    build_decision_queue_doc,
    render_coverage_statement_pdf,
    render_dossier_html,
    render_dossier_pdf,
    write_cross_reference_files,
    write_decision_queue_files,
    write_signed_coverage_statement,
)
from g1_concordance.security import (
    generate_keypair,
    sign_coverage_statement,
    verify_coverage_statement_dict,
)


def test_versioned_outputs_and_reportlab_pdfs(tmp_path: Path) -> None:
    ds1 = DatasetRecord(
        dataset_urn=urn_dataset("erp", "public", "customers"),
        system_id="erp",
        logical_system="erp",
        environment="production",
        schema_name="public",
        table_name="customers",
        owner="ERP Team",
        column_count=1,
    )
    ds2 = DatasetRecord(
        dataset_urn=urn_dataset("crm", "public", "customer"),
        system_id="crm",
        logical_system="crm",
        environment="production",
        schema_name="public",
        table_name="customer",
        owner="CRM Team",
        column_count=1,
    )
    ds_orphan = DatasetRecord(
        dataset_urn=urn_dataset("legacy", "public", "old_staging"),
        system_id="legacy",
        logical_system="legacy",
        environment="production",
        schema_name="public",
        table_name="old_staging",
        column_count=0,
    )
    fields = [
        FieldRecord(
            field_urn=urn_field("erp", "public", "customers", "email_addr"),
            dataset_urn=ds1.dataset_urn,
            system_id="erp",
            schema_name="public",
            table_name="customers",
            column_name="email_addr",
            raw_type="varchar(100)",
            canonical_type=CanonicalType.STRING,
            max_length=100,
        ),
        FieldRecord(
            field_urn=urn_field("crm", "public", "customer", "email_address"),
            dataset_urn=ds2.dataset_urn,
            system_id="crm",
            schema_name="public",
            table_name="customer",
            column_name="email_address",
            raw_type="varchar(255)",
            canonical_type=CanonicalType.STRING,
            max_length=255,
        ),
    ]
    res = run_matching_pipeline([ds1, ds2, ds_orphan], fields, [], MatchingConfig())
    prov = RunProvenance(
        run_id="run_test_out",
        scanner_version="0.1.0",
        config_hash="a" * 64,
        estate_snapshot_id="snap_1",
        ai_enabled=False,
    )
    kp = generate_keypair()
    cov_payload = CoverageStatementPayload(
        run_provenance=prov,
        project_id="proj_test",
        environment_class="production",
        systems=[
            SystemCoverageEntry(
                system_id="erp",
                logical_system="erp",
                environment="production",
                state=CoverageState.SCANNED,
                read_only_verified=True,
                tables_extracted=1,
                columns_extracted=1,
            ),
            SystemCoverageEntry(
                system_id="broken_sys",
                logical_system="broken",
                environment="production",
                state=CoverageState.DECLARED_BUT_NOT_REACHED,
                error="Connection timed out",
            ),
        ],
    )
    signed = sign_coverage_statement(cov_payload, kp)

    # Schema-validated JSON & CSV
    xref_doc = build_cross_reference_doc(prov, res.concepts)
    dq_doc = build_decision_queue_doc(prov, res.conflicts)
    xref_json, xref_csv = write_cross_reference_files(tmp_path, xref_doc)
    dq_json, dq_csv = write_decision_queue_files(tmp_path, dq_doc)
    cov_json = write_signed_coverage_statement(tmp_path, signed)

    assert xref_json.exists() and xref_csv.exists()
    assert dq_json.exists() and dq_csv.exists()
    assert cov_json.exists()

    # Verify signed coverage JSON
    ver = verify_coverage_statement_dict(
        json.loads(cov_json.read_text(encoding="utf-8")),
        trusted_fingerprint=kp.fingerprint,
    )
    assert ver.valid is True

    # HTML & ReportLab PDF dossier + Coverage Statement PDF
    html_path = render_dossier_html(
        tmp_path / "dossier.html",
        provenance=prov,
        coverage=signed,
        concepts=res.concepts,
        conflicts=res.conflicts,
        orphan_datasets=res.orphan_datasets,
        orphan_fields=res.orphan_fields,
        boilerplate_fields=res.boilerplate_fields,
    )
    pdf_path = render_dossier_pdf(
        tmp_path / "dossier.pdf",
        provenance=prov,
        coverage=signed,
        concepts=res.concepts,
        conflicts=res.conflicts,
        orphan_datasets=res.orphan_datasets,
        orphan_fields=res.orphan_fields,
        boilerplate_fields=res.boilerplate_fields,
    )
    cov_pdf = render_coverage_statement_pdf(tmp_path / "coverage_statement.pdf", signed)

    html_text = html_path.read_text(encoding="utf-8")
    assert "Named Orphan Report" in html_text
    assert "old_staging" in html_text
    assert "G1163RT Security Labs" in html_text
    assert pdf_path.read_bytes().startswith(b"%PDF-")
    assert cov_pdf.read_bytes().startswith(b"%PDF-")
