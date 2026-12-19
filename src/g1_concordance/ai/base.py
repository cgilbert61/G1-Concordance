"""Narrow 5-job AI provider interface and provider-terms metadata.

Phase 1 activates jobs 1, 4, and 5 (expansion, definition drafting, conflict
question drafting). Jobs 2 and 3 (embeddings, stored-procedure reading) are
defined in the interface and wire in with Phase 2's behavior layer.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class AIJobType(str, Enum):
    EXPAND_ABBREVIATIONS = "expand_abbreviations"  # Job 1 (Phase 1 active)
    COMPUTE_EMBEDDINGS = "compute_embeddings"  # Job 2 (Phase 2)
    ANALYZE_STORED_PROCEDURE = "analyze_stored_procedure"  # Job 3 (Phase 2)
    DRAFT_DEFINITION = "draft_definition"  # Job 4 (Phase 1 active)
    DRAFT_CONFLICT_QUESTION = "draft_conflict_question"  # Job 5 (Phase 1 active)


PROVIDER_TERMS_NOTICES: dict[str, dict[str, str]] = {
    "gemini": {
        "provider": "Google Gemini",
        "warning": (
            "Configuring Google Gemini sends sanitized, deduplicated metadata vocabulary "
            "(unique table/column tokens and cluster summaries) from this estate to Google's "
            "API under Google's data terms."
        ),
        "no_retention_note": (
            "Paid-tier Gemini API / Vertex AI endpoints offer zero-data-retention / "
            "no-training terms. Verify your Google Cloud / AI Studio billing tier before enabling."
        ),
    }
}


@dataclass
class AIResponse:
    data: Any
    provider: str
    model: str
    version: str
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


class AIProviderAdapter(ABC):
    """Pluggable 5-job AI provider interface. Engine never calls a vendor SDK directly."""

    provider_name: str = ""
    adapter_version: str = "1.0.0"

    def __init__(self, model: str) -> None:
        self.model = model

    @abstractmethod
    def expand_abbreviations(self, unique_tokens: list[str]) -> AIResponse:
        """Job 1 (Phase 1): Expand deduplicated abbreviations into canonical English words."""

    def compute_embeddings(self, unique_texts: list[str]) -> AIResponse:
        """Job 2 (Phase 2): Compute dense embeddings for deduplicated names/contexts."""
        raise NotImplementedError("AI job 2 (compute_embeddings) wires in with Phase 2.")

    def analyze_stored_procedure(self, sanitized_sql: str) -> AIResponse:
        """Job 3 (Phase 2): Extract join/lineage semantics from sanitized stored-procedure SQL."""
        raise NotImplementedError("AI job 3 (analyze_stored_procedure) wires in with Phase 2.")

    @abstractmethod
    def draft_definition(self, concept_name: str, member_summaries: list[str]) -> AIResponse:
        """Job 4 (Phase 1): Draft a plain-language candidate definition for a concept cluster."""

    @abstractmethod
    def draft_conflict_question(
        self,
        concept_name: str,
        conflict_type: str,
        definitions: list[dict[str, Any]],
    ) -> AIResponse:
        """Job 5 (Phase 1): Draft a plain-language decision question for a conflict."""
