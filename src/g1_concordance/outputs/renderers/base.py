"""Pluggable BuildPackRenderer interface for §3A vocabulary renderings.

A renderer is strictly a field mapping over the canonical decided build pack.
It enforces the §2 decided-only boundary, introduces no new content or
decisions, and makes no partnership, endorsement, or integration claims.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CanonicalBuildPack:
    """Canonical decided-only build pack data passed to §3A vocabulary renderers."""

    run_id: str
    project_id: str
    estate_name: str
    objects: list[dict[str, Any]] = field(default_factory=list)
    properties: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)


class BuildPackRenderer(ABC):
    """Abstract base class for pluggable Ontology Build Pack vocabulary renderers."""

    renderer_id: str = ""
    vocabulary_label: str = ""

    @abstractmethod
    def render(self, canonical_pack: CanonicalBuildPack, output_dir: Path) -> list[Path]:
        """Render the canonical decided pack into `output_dir` and return written file paths."""
