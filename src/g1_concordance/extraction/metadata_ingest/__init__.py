"""DataHub & OpenMetadata thin ingest adapters package."""

from g1_concordance.extraction.metadata_ingest.adapters import (
    DataHubIngestPack,
    OpenMetadataIngestPack,
    translate_datahub_records,
    translate_openmetadata_tables,
)

__all__ = [
    "DataHubIngestPack",
    "OpenMetadataIngestPack",
    "translate_datahub_records",
    "translate_openmetadata_tables",
]
