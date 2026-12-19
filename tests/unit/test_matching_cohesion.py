"""Unit tests for M4: cohesion-enforced clustering, must/cannot-link, conflicts, blast radius."""

from __future__ import annotations

from g1_concordance.matching import cluster_with_cohesion, run_matching_pipeline
from g1_concordance.models import (
    CanonicalType,
    ConceptTier,
    DatasetRecord,
    DecisionRecord,
    DecisionVerdict,
    FieldRecord,
    LineageEdge,
    MatchingConfig,
    PairScore,
    urn_dataset,
    urn_field,
    urn_lineage,
)


def test_cohesion_forbids_transitive_chaining() -> None:
    """A~B (0.90) and B~C (0.88), but A~C (0.20) MUST NOT merge into {A, B, C}."""
    scores = [
        PairScore(urn_a="urn:a", urn_b="urn:b", tier=ConceptTier.ENTITY, score=0.90),
        PairScore(urn_a="urn:b", urn_b="urn:c", tier=ConceptTier.ENTITY, score=0.88),
        PairScore(urn_a="urn:a", urn_b="urn:c", tier=ConceptTier.ENTITY, score=0.20),
    ]
    clusters = cluster_with_cohesion(
        scores, merge_threshold=0.75, min_intra_cluster_cohesion=0.70
    )
    assert len(clusters) == 1
    assert clusters[0].members == ("urn:a", "urn:b")
    assert clusters[0].min_pairwise_score == 0.90


def test_cannot_link_and_must_link_constraints() -> None:
    scores = [
        PairScore(urn_a="urn:a", urn_b="urn:b", tier=ConceptTier.ATTRIBUTE, score=0.95),
        PairScore(urn_a="urn:c", urn_b="urn:d", tier=ConceptTier.ATTRIBUTE, score=0.40),
    ]
    clusters = cluster_with_cohesion(
        scores,
        merge_threshold=0.75,
        min_intra_cluster_cohesion=0.70,
        cannot_link={("urn:a", "urn:b")},
        must_link={("urn:c", "urn:d")},
    )
    assert len(clusters) == 1
    assert clusters[0].members == ("urn:c", "urn:d")


def test_conflicts_blast_radius_and_boilerplate_exclusion() -> None:
    ds1 = urn_dataset("erp", "public", "customers")
    ds2 = urn_dataset("crm", "public", "customer")
    ds_ord = urn_dataset("erp", "public", "orders")
    ds_inv = urn_dataset("erp", "public", "invoices")

    datasets = [
        DatasetRecord(
            dataset_urn=ds1,
            system_id="erp",
            logical_system="erp",
            environment="production",
            schema_name="public",
            table_name="customers",
            owner="ERP Team",
            column_count=3,
        ),
        DatasetRecord(
            dataset_urn=ds2,
            system_id="crm",
            logical_system="crm",
            environment="production",
            schema_name="public",
            table_name="customer",
            owner="CRM Team",
            column_count=3,
        ),
    ]
    fields = [
        FieldRecord(
            field_urn=urn_field("erp", "public", "customers", "created_at"),
            dataset_urn=ds1,
            system_id="erp",
            schema_name="public",
            table_name="customers",
            column_name="created_at",
            raw_type="timestamptz",
            canonical_type=CanonicalType.TIMESTAMP,
            is_boilerplate=True,
        ),
        FieldRecord(
            field_urn=urn_field("crm", "public", "customer", "created_at"),
            dataset_urn=ds2,
            system_id="crm",
            schema_name="public",
            table_name="customer",
            column_name="created_at",
            raw_type="timestamptz",
            canonical_type=CanonicalType.TIMESTAMP,
            is_boilerplate=True,
        ),
        FieldRecord(
            field_urn=urn_field("erp", "public", "customers", "customer_id"),
            dataset_urn=ds1,
            system_id="erp",
            schema_name="public",
            table_name="customers",
            column_name="customer_id",
            raw_type="bigint",
            canonical_type=CanonicalType.INTEGER,
            is_primary_key=True,
            nullable=False,
        ),
        FieldRecord(
            field_urn=urn_field("crm", "public", "customer", "cust_id"),
            dataset_urn=ds2,
            system_id="crm",
            schema_name="public",
            table_name="customer",
            column_name="cust_id",
            raw_type="varchar(36)",
            canonical_type=CanonicalType.STRING,
            max_length=36,
            is_primary_key=True,
            nullable=False,
        ),
        FieldRecord(
            field_urn=urn_field("erp", "public", "customers", "email_addr"),
            dataset_urn=ds1,
            system_id="erp",
            schema_name="public",
            table_name="customers",
            column_name="email_addr",
            raw_type="varchar(120)",
            canonical_type=CanonicalType.STRING,
            max_length=120,
            nullable=False,
        ),
        FieldRecord(
            field_urn=urn_field("crm", "public", "customer", "email_address"),
            dataset_urn=ds2,
            system_id="crm",
            schema_name="public",
            table_name="customer",
            column_name="email_address",
            raw_type="varchar(255)",
            canonical_type=CanonicalType.STRING,
            max_length=255,
            nullable=True,
        ),
    ]
    lineage = [
        LineageEdge(
            edge_urn=urn_lineage(ds_ord, ds1),
            source_urn=ds_ord,
            target_urn=ds1,
            edge_type="FOREIGN_KEY",
        ),
        LineageEdge(
            edge_urn=urn_lineage(ds_inv, ds1),
            source_urn=ds_inv,
            target_urn=ds1,
            edge_type="FOREIGN_KEY",
        ),
    ]

    result = run_matching_pipeline(datasets, fields, lineage, MatchingConfig())
    # Boilerplate excluded from business concepts
    assert len(result.boilerplate_fields) == 2
    assert all(not c.is_boilerplate for c in result.concepts)
    # Entity cluster for customers <-> customer
    ent_concepts = [c for c in result.concepts if c.tier == ConceptTier.ENTITY]
    assert len(ent_concepts) == 1
    # Conflicts detected with blast radius = 2
    conflict_types = {c.conflict_type for c in result.conflicts}
    assert "TYPE_MISMATCH" in conflict_types
    assert "LENGTH_MISMATCH" in conflict_types
    assert "NULLABILITY_MISMATCH" in conflict_types
    assert all(c.blast_radius == 2 for c in result.conflicts)

    # Decision reopening when evidence hash moves
    dec = DecisionRecord(
        decision_id="d1",
        urn_a=urn_field("erp", "public", "customers", "email_addr"),
        urn_b=urn_field("crm", "public", "customer", "email_address"),
        verdict=DecisionVerdict.SAME_CONCEPT,
        evidence_hash="stale_hash_from_prev_run",
        decider_name="Taylor Morgan",
    )
    result2 = run_matching_pipeline(datasets, fields, lineage, MatchingConfig(), decisions=[dec])
    assert "d1" in result2.reopened_decision_ids
