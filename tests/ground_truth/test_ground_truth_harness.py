"""Ground-truth synthetic estate precision/recall harness & No-AI byte-for-byte determinism check.

Per Work Order §2 & §9:
- Reports precision and recall separately (enforcing the false-merge asymmetry).
- Asserts No-AI runs are deterministic byte for byte.
"""

from __future__ import annotations

from g1_concordance.matching import run_matching_pipeline
from g1_concordance.models import (
    CanonicalType,
    ConceptTier,
    DatasetRecord,
    FieldRecord,
    LineageEdge,
    MatchingConfig,
    canonical_pair,
    urn_dataset,
    urn_field,
    urn_lineage,
)
from g1_concordance.normalization import classify_fields_boilerplate
from g1_concordance.security.jcs import jcs_dumps_bytes


def _build_ground_truth_estate() -> (
    tuple[
        list[DatasetRecord],
        list[FieldRecord],
        list[LineageEdge],
        set[tuple[str, str]],
        set[tuple[str, str]],
    ]
):
    """Build a synthetic multi-system estate with planted matches, traps, and conflicts."""
    ds_specs = [
        ("erp", "core", "customers", "ERP"),
        ("crm", "sales", "customer_accounts", "CRM"),
        ("billing", "fin", "invoices", "Finance"),
        ("erp", "core", "invoice_headers", "ERP"),
        ("iam", "auth", "user_sessions", "Security"),
        ("portal", "web", "sessions", "Web"),
        ("legacy", "archive", "audit_archive_2019", "Legacy"),  # Intentional orphan
    ]
    datasets = [
        DatasetRecord(
            dataset_urn=urn_dataset(s, sch, tbl),
            system_id=s,
            logical_system=s,
            environment="production",
            schema_name=sch,
            table_name=tbl,
            owner=own,
        )
        for s, sch, tbl, own in ds_specs
    ]

    def _f(
        s: str,
        sch: str,
        tbl: str,
        col: str,
        raw: str,
        ctype: CanonicalType,
        *,
        max_len: int | None = None,
        nullable: bool = True,
        pk: bool = False,
        enums: list[str] | None = None,
    ) -> FieldRecord:
        return FieldRecord(
            field_urn=urn_field(s, sch, tbl, col),
            dataset_urn=urn_dataset(s, sch, tbl),
            system_id=s,
            schema_name=sch,
            table_name=tbl,
            column_name=col,
            raw_type=raw,
            canonical_type=ctype,
            max_length=max_len,
            nullable=nullable,
            is_primary_key=pk,
            enum_values=enums or [],
        )

    fields = [
        # ERP customers
        _f("erp", "core", "customers", "id", "bigint", CanonicalType.INTEGER, pk=True, nullable=False),
        _f("erp", "core", "customers", "created_at", "timestamptz", CanonicalType.TIMESTAMP, nullable=False),
        _f("erp", "core", "customers", "cust_email", "varchar(120)", CanonicalType.STRING, max_len=120, nullable=False),
        _f("erp", "core", "customers", "cust_status", "enum", CanonicalType.ENUM, enums=["ACTIVE", "CLOSED"]),
        # CRM customer_accounts
        _f("crm", "sales", "customer_accounts", "id", "uuid", CanonicalType.UUID, pk=True, nullable=False),
        _f("crm", "sales", "customer_accounts", "created_at", "timestamptz", CanonicalType.TIMESTAMP, nullable=False),
        _f("crm", "sales", "customer_accounts", "customer_email", "varchar(255)", CanonicalType.STRING, max_len=255, nullable=True),
        _f("crm", "sales", "customer_accounts", "customer_status", "enum", CanonicalType.ENUM, enums=["ACTIVE", "SUSPENDED", "CLOSED"]),
        # Billing invoices
        _f("billing", "fin", "invoices", "inv_amt", "numeric(12,2)", CanonicalType.DECIMAL, nullable=False),
        _f("billing", "fin", "invoices", "curr_cd", "char(3)", CanonicalType.STRING, max_len=3, nullable=False),
        # ERP invoice_headers
        _f("erp", "core", "invoice_headers", "invoice_amount", "numeric(18,4)", CanonicalType.DECIMAL, nullable=False),
        _f("erp", "core", "invoice_headers", "currency_code", "varchar(10)", CanonicalType.STRING, max_len=10, nullable=False),
        # IAM user_sessions vs Portal sessions
        _f("iam", "auth", "user_sessions", "sess_token", "varchar(64)", CanonicalType.STRING, max_len=64, nullable=False),
        _f("portal", "web", "sessions", "session_token", "text", CanonicalType.STRING, nullable=False),
        # Legacy orphan column (must not falsely merge)
        _f("legacy", "archive", "audit_archive_2019", "archive_checksum", "varchar(64)", CanonicalType.STRING, max_len=64),
    ]
    fields = classify_fields_boilerplate(fields, MatchingConfig())

    lineage = [
        LineageEdge(
            edge_urn=urn_lineage(
                urn_dataset("billing", "fin", "invoices"),
                urn_dataset("erp", "core", "customers"),
            ),
            source_urn=urn_dataset("billing", "fin", "invoices"),
            target_urn=urn_dataset("erp", "core", "customers"),
            edge_type="FOREIGN_KEY",
        )
    ]

    expected_entity_pairs = {
        canonical_pair(
            urn_dataset("erp", "core", "customers"),
            urn_dataset("crm", "sales", "customer_accounts"),
        ),
        canonical_pair(
            urn_dataset("billing", "fin", "invoices"),
            urn_dataset("erp", "core", "invoice_headers"),
        ),
        canonical_pair(
            urn_dataset("iam", "auth", "user_sessions"),
            urn_dataset("portal", "web", "sessions"),
        ),
    }

    expected_attribute_pairs = {
        canonical_pair(
            urn_field("erp", "core", "customers", "cust_email"),
            urn_field("crm", "sales", "customer_accounts", "customer_email"),
        ),
        canonical_pair(
            urn_field("erp", "core", "customers", "cust_status"),
            urn_field("crm", "sales", "customer_accounts", "customer_status"),
        ),
        canonical_pair(
            urn_field("billing", "fin", "invoices", "inv_amt"),
            urn_field("erp", "core", "invoice_headers", "invoice_amount"),
        ),
        canonical_pair(
            urn_field("billing", "fin", "invoices", "curr_cd"),
            urn_field("erp", "core", "invoice_headers", "currency_code"),
        ),
        canonical_pair(
            urn_field("iam", "auth", "user_sessions", "sess_token"),
            urn_field("portal", "web", "sessions", "session_token"),
        ),
    }
    return datasets, fields, lineage, expected_entity_pairs, expected_attribute_pairs


def _precision_recall(
    predicted: set[tuple[str, str]], expected: set[tuple[str, str]]
) -> tuple[float, float]:
    tp = len(predicted & expected)
    precision = tp / len(predicted) if predicted else 1.0
    recall = tp / len(expected) if expected else 1.0
    return precision, recall


def test_ground_truth_precision_and_recall_separate() -> None:
    datasets, fields, lineage, exp_ent, exp_attr = _build_ground_truth_estate()
    res = run_matching_pipeline(datasets, fields, lineage, MatchingConfig(), reduced_signal=True)

    pred_ent: set[tuple[str, str]] = set()
    pred_attr: set[tuple[str, str]] = set()
    for concept in res.concepts:
        urns = [m.member_urn for m in concept.members]
        for i in range(len(urns)):
            for j in range(i + 1, len(urns)):
                p = canonical_pair(urns[i], urns[j])
                if concept.tier == ConceptTier.ENTITY:
                    pred_ent.add(p)
                else:
                    pred_attr.add(p)

    ent_precision, ent_recall = _precision_recall(pred_ent, exp_ent)
    attr_precision, attr_recall = _precision_recall(pred_attr, exp_attr)

    # False-merge asymmetry: precision must be strictly high (1.0 on ground-truth fixture)
    assert ent_precision == 1.0, f"Entity precision={ent_precision}, recall={ent_recall}"
    assert ent_recall >= 0.90, f"Entity precision={ent_precision}, recall={ent_recall}"
    assert attr_precision == 1.0, f"Attribute precision={attr_precision}, recall={attr_recall}"
    assert attr_recall >= 0.90, f"Attribute precision={attr_precision}, recall={attr_recall}"

    # Orphan dataset must be captured in orphan report
    orphan_ds_urns = {d.dataset_urn for d in res.orphan_datasets}
    assert urn_dataset("legacy", "archive", "audit_archive_2019") in orphan_ds_urns

    # Planted conflicts must surface
    cfl_types = {c.conflict_type for c in res.conflicts}
    assert "LENGTH_MISMATCH" in cfl_types
    assert "CODESET_MISMATCH" in cfl_types
    assert "NULLABILITY_MISMATCH" in cfl_types


def test_no_ai_mode_byte_for_byte_determinism() -> None:
    datasets, fields, lineage, _, _ = _build_ground_truth_estate()
    cfg = MatchingConfig()
    run1 = run_matching_pipeline(datasets, fields, lineage, cfg, reduced_signal=True)
    run2 = run_matching_pipeline(datasets, fields, lineage, cfg, reduced_signal=True)

    bytes1 = jcs_dumps_bytes(
        {
            "concepts": [c.model_dump(mode="json") for c in run1.concepts],
            "conflicts": [c.model_dump(mode="json") for c in run1.conflicts],
            "scores": [s.model_dump(mode="json") for s in run1.pair_scores],
        }
    )
    bytes2 = jcs_dumps_bytes(
        {
            "concepts": [c.model_dump(mode="json") for c in run2.concepts],
            "conflicts": [c.model_dump(mode="json") for c in run2.conflicts],
            "scores": [s.model_dump(mode="json") for s in run2.pair_scores],
        }
    )
    assert bytes1 == bytes2
