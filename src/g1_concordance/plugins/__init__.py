"""Plugins package."""

from g1_concordance.plugins.interfaces import (
    DialectPack,
    ExtractionBatch,
    ReadOnlyCheckResult,
    SaaSConnector,
    get_dialect,
    list_dialects,
    register_dialect,
)

__all__ = [
    "DialectPack",
    "ExtractionBatch",
    "ReadOnlyCheckResult",
    "SaaSConnector",
    "get_dialect",
    "list_dialects",
    "register_dialect",
]
