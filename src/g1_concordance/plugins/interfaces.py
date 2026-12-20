"""Documented plugin interfaces for G1 Concordance.

Contributors can add a database dialect pack, a SaaS describe connector, or an
AI provider adapter by implementing these ABCs without forking the engine.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field

from g1_concordance.models import (
    CodeSetRecord,
    ConstraintRecord,
    DatasetRecord,
    FieldRecord,
    LineageEdge,
    SystemConfig,
)


@dataclass
class ReadOnlyCheckResult:
    passed: bool
    checked_schemas: list[str] = field(default_factory=list)
    write_privileges: list[str] = field(default_factory=list)
    message: str = ""


@dataclass
class ExtractionBatch:
    datasets: list[DatasetRecord] = field(default_factory=list)
    fields: list[FieldRecord] = field(default_factory=list)
    constraints: list[ConstraintRecord] = field(default_factory=list)
    codesets: list[CodeSetRecord] = field(default_factory=list)
    lineage_edges: list[LineageEdge] = field(default_factory=list)


class DialectPack(ABC):
    """Plugin interface for database catalog extraction packs."""

    dialect_name: str = ""

    @abstractmethod
    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        """Connect read-only and verify privileges from catalog views only (never trial writes)."""

    @abstractmethod
    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        """Stream normalized catalog batches for declared in-scope schemas."""

    def compute_catalog_fingerprint(
        self, system: SystemConfig, password: str | None = None
    ) -> str | None:
        """Optional lightweight catalog fingerprint for incremental rescan (None if unsupported)."""
        return None


class SaaSConnector(ABC):
    """Plugin interface for SaaS REST describe connectors (Phase 3)."""

    vendor_name: str = ""

    @abstractmethod
    def describe_objects(self, system: SystemConfig, token: str | None = None) -> ExtractionBatch:
        """Describe objects and fields via the vendor's metadata REST API."""


_DIALECT_REGISTRY: dict[str, type[DialectPack]] = {}


def register_dialect(pack_cls: type[DialectPack]) -> type[DialectPack]:
    if not pack_cls.dialect_name:
        raise ValueError("DialectPack must define dialect_name")
    _DIALECT_REGISTRY[pack_cls.dialect_name.lower()] = pack_cls
    return pack_cls


def get_dialect(name: str) -> DialectPack:
    key = name.strip().lower()
    if key not in _DIALECT_REGISTRY:
        raise KeyError(f"Unknown dialect pack '{name}'. Registered: {sorted(_DIALECT_REGISTRY)}")
    return _DIALECT_REGISTRY[key]()


def list_dialects() -> list[str]:
    return sorted(_DIALECT_REGISTRY.keys())
