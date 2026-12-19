"""Extraction package — registers all built-in dialect packs on import."""

import g1_concordance.extraction.catalogs  # noqa: F401
import g1_concordance.extraction.dialects  # noqa: F401
import g1_concordance.extraction.metadata_ingest  # noqa: F401
import g1_concordance.extraction.saas  # noqa: F401
from g1_concordance.extraction.postgres import (
    PostgresDialectPack,
    verify_postgres_read_only_catalog,
)
from g1_concordance.extraction.reachability import open_reachability_endpoint
from g1_concordance.extraction.synthetic import SyntheticDialectPack

__all__ = [
    "PostgresDialectPack",
    "SyntheticDialectPack",
    "open_reachability_endpoint",
    "verify_postgres_read_only_catalog",
]
