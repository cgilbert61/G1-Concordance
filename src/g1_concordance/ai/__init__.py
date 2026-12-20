"""AI layer package."""

from g1_concordance.ai.base import (
    PROVIDER_TERMS_NOTICES,
    AIJobType,
    AIProviderAdapter,
    AIResponse,
)
from g1_concordance.ai.controller import (
    AIController,
    CostEstimate,
    has_valid_terms_acknowledgement,
)
from g1_concordance.ai.gemini import (
    AVAILABLE_GEMINI_MODELS,
    DEFAULT_GEMINI_MODEL,
    GeminiProviderAdapter,
)

__all__ = [
    "AIController",
    "AIJobType",
    "AIProviderAdapter",
    "AIResponse",
    "AVAILABLE_GEMINI_MODELS",
    "CostEstimate",
    "DEFAULT_GEMINI_MODEL",
    "GeminiProviderAdapter",
    "PROVIDER_TERMS_NOTICES",
    "has_valid_terms_acknowledgement",
]
