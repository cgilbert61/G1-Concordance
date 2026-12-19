"""Storage package."""

from g1_concordance.storage.base import GraphStore
from g1_concordance.storage.duckdb_store import DuckDBGraphStore

__all__ = ["DuckDBGraphStore", "GraphStore"]
