"""Core domain models, enums, and DataHub/OpenMetadata-aligned URN helpers."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class EnvironmentClass(str, Enum):
    PRODUCTION = "production"
    TEST = "test"
    DEVELOPMENT = "development"
    SANDBOX = "sandbox"


class CoverageState(str, Enum):
    SCANNED = "scanned"
    FOUND_BUT_NOT_READ = "found_but_not_read"
    DECLARED_BUT_NOT_REACHED = "declared_but_not_reached"
    NEVER_DECLARED = "never_declared"


class ConceptTier(str, Enum):
    ENTITY = "entity"
    ATTRIBUTE = "attribute"


class CanonicalType(str, Enum):
    INTEGER = "INTEGER"
    DECIMAL = "DECIMAL"
    STRING = "STRING"
    BOOLEAN = "BOOLEAN"
    DATE = "DATE"
    TIMESTAMP = "TIMESTAMP"
    UUID = "UUID"
    JSON = "JSON"
    BINARY = "BINARY"
    ENUM = "ENUM"
    ARRAY = "ARRAY"
    OTHER = "OTHER"


class DecisionVerdict(str, Enum):
    SAME_CONCEPT = "SAME_CONCEPT"
    DIFFERENT_CONCEPT = "DIFFERENT_CONCEPT"


class RunStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


_URN_SAFE_RE = re.compile(r"[^a-zA-Z0-9._:/-]+")


def _norm_part(part: str) -> str:
    return _URN_SAFE_RE.sub("_", part.strip().lower())


def urn_system(environment: str, logical_system: str, system_id: str) -> str:
    return f"urn:g1c:system:{_norm_part(environment)}:{_norm_part(logical_system)}:{_norm_part(system_id)}"


def urn_dataset(system_id: str, schema_name: str, table_name: str) -> str:
    return f"urn:g1c:dataset:{_norm_part(system_id)}:{_norm_part(schema_name)}.{_norm_part(table_name)}"


def urn_field(system_id: str, schema_name: str, table_name: str, column_name: str) -> str:
    return (
        f"urn:g1c:field:{_norm_part(system_id)}:"
        f"{_norm_part(schema_name)}.{_norm_part(table_name)}.{_norm_part(column_name)}"
    )


def urn_codeset(system_id: str, schema_name: str, table_name: str, column_name: str) -> str:
    return (
        f"urn:g1c:codeset:{_norm_part(system_id)}:"
        f"{_norm_part(schema_name)}.{_norm_part(table_name)}.{_norm_part(column_name)}"
    )


def urn_lineage(source_urn: str, target_urn: str) -> str:
    return f"urn:g1c:lineage:{source_urn}->{target_urn}"


def urn_concept(tier: ConceptTier, member_urns: list[str]) -> str:
    canonical = "|".join(sorted(set(member_urns)))
    digest = hashlib.sha256(f"{tier.value}:{canonical}".encode()).hexdigest()[:16]
    return f"urn:g1c:concept:{tier.value}:{digest}"


def canonical_pair(urn_a: str, urn_b: str) -> tuple[str, str]:
    return (urn_a, urn_b) if urn_a <= urn_b else (urn_b, urn_a)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Configuration models
# ---------------------------------------------------------------------------


class ReadOnlyOverride(BaseModel):
    approved_by: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)


class SSHTunnelConfig(BaseModel):
    bastion_host: str
    bastion_port: int = 22
    bastion_user: str
    key_secret_ref: str | None = None


class SystemConfig(BaseModel):
    system_id: str = Field(..., min_length=1)
    logical_system: str = Field(..., min_length=1)
    environment: EnvironmentClass = EnvironmentClass.PRODUCTION
    dialect: str = "postgres"
    host: str = "localhost"
    port: int = 5432
    database: str = ""
    username: str | None = None
    in_scope_schemas: list[str] = Field(default_factory=lambda: ["public"])
    secret_ref: str | None = None
    owner: str | None = None
    ssh_tunnel: SSHTunnelConfig | None = None
    read_only_override: ReadOnlyOverride | None = None
    chunk_size: int = Field(default=500, ge=10, le=50000)
    # Optional path to a synthetic/sample JSON catalog for offline evaluation
    synthetic_catalog_path: str | None = None
    # Phase 2: optional query history / ETL SQL & stored procedure paths
    query_history_path: str | None = None
    stored_procedures_path: str | None = None
    # Phase 3: SaaS / existing-catalog / DataHub / OpenMetadata options
    saas_config: dict[str, Any] = Field(default_factory=dict)
    catalog_ingest_path: str | None = None
    # Phase 4: per-system opt-in profiling sketches (records never move)
    enable_profiling: bool = False


class AIConfig(BaseModel):
    enabled: bool = False
    provider: str | None = None
    model: str | None = None
    max_cost_usd: float = Field(default=1.0, ge=0.0)
    terms_acknowledged: bool = False
    terms_acknowledged_by: str | None = None
    terms_acknowledged_at: str | None = None
    terms_acknowledged_provider: str | None = None
    http_proxy: str | None = None


class MatchingConfig(BaseModel):
    entity_match_threshold: float = Field(default=0.72, ge=0.0, le=1.0)
    attribute_match_threshold: float = Field(default=0.78, ge=0.0, le=1.0)
    min_intra_cluster_cohesion: float = Field(default=0.70, ge=0.0, le=1.0)
    boilerplate_columns: list[str] = Field(
        default_factory=lambda: [
            "id",
            "created_at",
            "updated_at",
            "deleted_at",
            "created_by",
            "updated_by",
            "modified_at",
            "modified_by",
            "is_active",
            "is_deleted",
            "version",
            "row_version",
            "etl_loaded_at",
            "ingested_at",
            "status",
            "flag",
        ]
    )
    boilerplate_suffixes: list[str] = Field(
        default_factory=lambda: [
            "_at",
            "_ts",
            "_timestamp",
            "_seq",
        ]
    )
    boilerplate_exact_patterns: list[str] = Field(
        default_factory=lambda: [
            "timestamp",
        ]
    )


class EstateConfig(BaseModel):
    schema_version: str = "1.0.0"
    project_name: str = Field(..., min_length=1)
    environment_class: EnvironmentClass = EnvironmentClass.PRODUCTION
    systems: list[SystemConfig] = Field(default_factory=list)
    ai: AIConfig = Field(default_factory=AIConfig)
    matching: MatchingConfig = Field(default_factory=MatchingConfig)
    declared_etl_lineage: list[dict[str, str]] = Field(default_factory=list)

    @field_validator("schema_version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        if value != "1.0.0":
            raise ValueError(f"Unsupported estate config schema_version: {value}")
        return value


# ---------------------------------------------------------------------------
# Graph / Pipeline domain models
# ---------------------------------------------------------------------------


class RunProvenance(BaseModel):
    run_id: str
    scanner_version: str
    config_hash: str
    estate_snapshot_id: str
    ai_enabled: bool = False
    ai_provider: str | None = None
    ai_model: str | None = None
    ai_version: str | None = None


class DatasetRecord(BaseModel):
    dataset_urn: str
    system_id: str
    logical_system: str
    environment: str
    schema_name: str
    table_name: str
    object_type: str = "TABLE"
    comment: str | None = None
    view_sql: str | None = None
    owner: str | None = None
    column_count: int = 0


class FieldRecord(BaseModel):
    field_urn: str
    dataset_urn: str
    system_id: str
    schema_name: str
    table_name: str
    column_name: str
    ordinal_position: int = 1
    raw_type: str
    canonical_type: CanonicalType
    max_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None
    nullable: bool = True
    is_primary_key: bool = False
    is_foreign_key: bool = False
    is_unique: bool = False
    is_boilerplate: bool = False
    default_expr: str | None = None
    comment: str | None = None
    enum_values: list[str] = Field(default_factory=list)


class ConstraintRecord(BaseModel):
    constraint_urn: str
    dataset_urn: str
    system_id: str
    constraint_name: str
    constraint_type: str  # PRIMARY_KEY, FOREIGN_KEY, UNIQUE, CHECK
    columns: list[str] = Field(default_factory=list)
    ref_dataset_urn: str | None = None
    ref_columns: list[str] = Field(default_factory=list)
    check_clause: str | None = None


class CodeSetRecord(BaseModel):
    codeset_urn: str
    field_urn: str
    system_id: str
    name: str
    values: list[str] = Field(default_factory=list)
    source_kind: str = "ENUM"  # ENUM | CHECK


class LineageEdge(BaseModel):
    edge_urn: str
    source_urn: str
    target_urn: str
    edge_type: str  # FOREIGN_KEY | VIEW_DEPENDENCY | DECLARED_ETL
    weight: float = 1.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class PairEvidence(BaseModel):
    name_score: float = 0.0
    type_score: float = 0.0
    key_score: float = 0.0
    context_score: float = 0.0
    join_graph_score: float = 0.0
    embedding_score: float = 0.0
    value_overlap_score: float = 0.0
    expanded_tokens_a: list[str] = Field(default_factory=list)
    expanded_tokens_b: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    ai_generated: bool = False
    ai_provider: str | None = None
    ai_model: str | None = None


class PairScore(BaseModel):
    urn_a: str
    urn_b: str
    tier: ConceptTier
    score: float
    reduced_signal: bool = True
    evidence: PairEvidence = Field(default_factory=PairEvidence)


class ConceptMember(BaseModel):
    concept_urn: str
    member_urn: str
    tier: ConceptTier
    system_id: str
    schema_name: str
    table_name: str
    column_name: str | None = None
    canonical_type: str | None = None
    cohesion_score: float = 1.0
    is_boilerplate: bool = False


class ConceptRecord(BaseModel):
    concept_urn: str
    name: str
    tier: ConceptTier
    parent_entity_urn: str | None = None
    min_pairwise_score: float = 1.0
    avg_pairwise_score: float = 1.0
    member_count: int = 0
    reduced_signal: bool = True
    is_boilerplate: bool = False
    definition: str | None = None
    definition_ai_generated: bool = False
    definition_ai_provider: str | None = None
    definition_ai_model: str | None = None
    members: list[ConceptMember] = Field(default_factory=list)


class ConflictRecord(BaseModel):
    conflict_id: str
    concept_urn: str
    concept_name: str
    tier: ConceptTier
    conflict_type: str  # TYPE_MISMATCH, LENGTH_MISMATCH, CODESET_MISMATCH, UNIQUENESS_MISMATCH, NULLABILITY_MISMATCH, DEFINITION_MISMATCH
    blast_radius: int = 0
    owner: str | None = None
    evidence_hash: str
    member_pairs: list[tuple[str, str]] = Field(default_factory=list)
    definitions: list[dict[str, Any]] = Field(default_factory=list)
    question: str
    question_ai_generated: bool = False
    question_ai_provider: str | None = None
    question_ai_model: str | None = None


class DecisionRecord(BaseModel):
    decision_id: str
    urn_a: str
    urn_b: str
    verdict: DecisionVerdict
    evidence_hash: str
    decider_name: str = Field(..., min_length=1)
    rationale: str = ""
    decided_at: str = Field(default_factory=utc_now_iso)
    reopened: bool = False


class SystemCoverageEntry(BaseModel):
    system_id: str
    logical_system: str
    environment: str
    state: CoverageState
    in_scope_schemas: list[str] = Field(default_factory=list)
    read_only_verified: bool | None = None
    read_only_override_by: str | None = None
    error: str | None = None
    tables_extracted: int = 0
    columns_extracted: int = 0


class EnvironmentCopyEntry(BaseModel):
    logical_system: str
    primary_system_id: str
    copy_system_id: str
    copy_environment: str


class BehaviorEvidenceWindow(BaseModel):
    system_id: str
    window_start: str | None = None
    window_end: str | None = None
    retention_days: float = 0.0
    query_count: int = 0
    source_kind: str = "query_history"


class ProfileSketchRecord(BaseModel):
    field_urn: str
    system_id: str
    distinct_count: int = 0
    null_count: int = 0
    row_count: int = 0
    minhash: list[int] = Field(default_factory=list)
    computed_at: str = Field(default_factory=utc_now_iso)


class ScorerWeights(BaseModel):
    name_weight: float = 0.55
    type_weight: float = 0.18
    key_weight: float = 0.10
    context_weight: float = 0.17
    join_weight: float = 0.0
    embedding_weight: float = 0.0
    value_overlap_weight: float = 0.0


class CoverageStatementPayload(BaseModel):
    run_provenance: RunProvenance
    project_id: str
    environment_class: str
    systems: list[SystemCoverageEntry] = Field(default_factory=list)
    environment_copies: list[EnvironmentCopyEntry] = Field(default_factory=list)
    profiled_systems: list[str] = Field(default_factory=list)
    behavior_windows: list[BehaviorEvidenceWindow] = Field(default_factory=list)
    ai_contribution: dict[str, Any] = Field(default_factory=dict)


class SignatureBlock(BaseModel):
    algorithm: str = "Ed25519+ML-DSA-65"
    canonicalization: str = "RFC8785-JCS"
    key_fingerprint: str
    public_key_pem: str
    signature_b64: str
    mldsa65_key_fingerprint: str | None = None
    mldsa65_public_key_b64: str | None = None
    mldsa65_signature_b64: str | None = None


class SignedCoverageStatement(BaseModel):
    schema_version: str = "1.1.0"
    statement: CoverageStatementPayload
    signature: SignatureBlock


class SanitizationEvent(BaseModel):
    run_id: str
    object_urn: str
    field_name: str
    rule_id: str
    redaction_count: int = 1
    timestamp: str = Field(default_factory=utc_now_iso)


class AIAuditEntry(BaseModel):
    run_id: str
    job_type: str
    provider: str
    model: str
    payload_json: str
    redactions_applied: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    cached: bool = False
    timestamp: str = Field(default_factory=utc_now_iso)


class ActivityLogEntry(BaseModel):
    event_id: str
    project_id: str
    action: str
    actor: str = Field(..., min_length=1)
    details: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=utc_now_iso)
