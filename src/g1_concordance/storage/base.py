"""Abstract GraphStore interface behind which DuckDB (and future server stores) sit."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from g1_concordance.models import (
    ActivityLogEntry,
    AIAuditEntry,
    CodeSetRecord,
    ConceptRecord,
    ConflictRecord,
    ConstraintRecord,
    DatasetRecord,
    DecisionRecord,
    FieldRecord,
    LineageEdge,
    PairScore,
    RunProvenance,
    RunStatus,
    SanitizationEvent,
    SystemCoverageEntry,
)


class GraphStore(ABC):
    """Storage abstraction for G1 Concordance project graphs."""

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def schema_version(self) -> int: ...

    @abstractmethod
    def ensure_project(self, project_id: str, name: str, environment_class: str) -> None: ...

    @abstractmethod
    def create_run(self, project_id: str, provenance: RunProvenance) -> None: ...

    @abstractmethod
    def update_run_status(
        self,
        run_id: str,
        status: RunStatus,
        stage: str,
        error: str | None = None,
    ) -> None: ...

    @abstractmethod
    def list_runs(self, project_id: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_run(self, run_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def insert_datasets(self, run_id: str, datasets: list[DatasetRecord]) -> None: ...

    @abstractmethod
    def insert_fields(self, run_id: str, fields: list[FieldRecord]) -> None: ...

    @abstractmethod
    def insert_constraints(self, run_id: str, constraints: list[ConstraintRecord]) -> None: ...

    @abstractmethod
    def insert_codesets(self, run_id: str, codesets: list[CodeSetRecord]) -> None: ...

    @abstractmethod
    def insert_lineage_edges(self, run_id: str, edges: list[LineageEdge]) -> None: ...

    @abstractmethod
    def get_datasets(self, run_id: str) -> list[DatasetRecord]: ...

    @abstractmethod
    def get_fields(self, run_id: str) -> list[FieldRecord]: ...

    @abstractmethod
    def get_constraints(self, run_id: str) -> list[ConstraintRecord]: ...

    @abstractmethod
    def get_codesets(self, run_id: str) -> list[CodeSetRecord]: ...

    @abstractmethod
    def get_lineage_edges(self, run_id: str) -> list[LineageEdge]: ...

    @abstractmethod
    def insert_pair_scores(self, run_id: str, scores: list[PairScore]) -> None: ...

    @abstractmethod
    def insert_concepts(self, run_id: str, concepts: list[ConceptRecord]) -> None: ...

    @abstractmethod
    def get_concepts(self, run_id: str) -> list[ConceptRecord]: ...

    @abstractmethod
    def insert_conflicts(self, run_id: str, conflicts: list[ConflictRecord]) -> None: ...

    @abstractmethod
    def get_conflicts(self, run_id: str) -> list[ConflictRecord]: ...

    @abstractmethod
    def save_decision(self, decision: DecisionRecord) -> None: ...

    @abstractmethod
    def list_decisions(self) -> list[DecisionRecord]: ...

    @abstractmethod
    def save_coverage_entries(self, run_id: str, entries: list[SystemCoverageEntry]) -> None: ...

    @abstractmethod
    def get_coverage_entries(self, run_id: str) -> list[SystemCoverageEntry]: ...

    @abstractmethod
    def append_sanitization_events(self, events: list[SanitizationEvent]) -> None: ...

    @abstractmethod
    def list_sanitization_events(self, run_id: str) -> list[SanitizationEvent]: ...

    @abstractmethod
    def append_ai_audit(self, entry: AIAuditEntry) -> None: ...

    @abstractmethod
    def list_ai_audit(self, run_id: str | None = None) -> list[AIAuditEntry]: ...

    @abstractmethod
    def get_ai_cache(self, cache_key: str) -> str | None: ...

    @abstractmethod
    def set_ai_cache(
        self, cache_key: str, job_type: str, provider: str, model: str, response_json: str
    ) -> None: ...

    @abstractmethod
    def append_activity(self, entry: ActivityLogEntry) -> None: ...

    @abstractmethod
    def list_activity(self, project_id: str) -> list[ActivityLogEntry]: ...

    @abstractmethod
    def record_signing_key(
        self, fingerprint: str, public_key_pem: str, *, is_active: bool = True
    ) -> None: ...

    @abstractmethod
    def list_signing_keys(self) -> list[dict[str, Any]]: ...

    @abstractmethod
    def save_behavior_windows(self, run_id: str, windows: list[Any]) -> None: ...

    @abstractmethod
    def get_behavior_windows(self, run_id: str) -> list[Any]: ...

    @abstractmethod
    def save_system_fingerprint(
        self, project_id: str, system_id: str, fingerprint: str, run_id: str
    ) -> None: ...

    @abstractmethod
    def get_system_fingerprint(self, project_id: str, system_id: str) -> tuple[str, str] | None: ...

    @abstractmethod
    def save_profile_sketches(self, run_id: str, sketches: list[Any]) -> None: ...

    @abstractmethod
    def get_profile_sketches(self, run_id: str) -> list[Any]: ...

    @abstractmethod
    def save_scorer_weights(
        self,
        project_id: str,
        weights: dict[str, float],
        *,
        actor: str,
        sample_count: int,
        precision_val: float | None = None,
        recall_val: float | None = None,
    ) -> int: ...

    @abstractmethod
    def get_latest_scorer_weights(self, project_id: str) -> dict[str, Any] | None: ...
