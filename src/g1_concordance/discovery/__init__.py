"""Discovery package (declared config, cloud control planes, declared-range port fingerprinting)."""

from g1_concordance.discovery.cloud import (
    discover_aws_rds,
    discover_azure_sql,
    discover_gcp_cloudsql,
)
from g1_concordance.discovery.declared import (
    DiscoveryResult,
    discover_from_connection_strings,
    discover_from_dbt_profiles,
    discover_from_estate_config,
)
from g1_concordance.discovery.network import (
    STANDARD_DB_PORTS,
    FingerprintedEndpoint,
    fingerprint_declared_ranges,
    validate_host_in_declared_ranges,
)

__all__ = [
    "DiscoveryResult",
    "FingerprintedEndpoint",
    "STANDARD_DB_PORTS",
    "discover_aws_rds",
    "discover_azure_sql",
    "discover_from_connection_strings",
    "discover_from_dbt_profiles",
    "discover_from_estate_config",
    "discover_gcp_cloudsql",
    "fingerprint_declared_ranges",
    "validate_host_in_declared_ranges",
]
