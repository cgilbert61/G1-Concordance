"""Declared-configuration discovery (Phase 1).

Discovers systems strictly from declared configuration files (estate YAML/JSON,
dbt profiles.yml, declared connection-string lists). Separates in-scope
environment systems from cross-environment copies of the same logical_system.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yaml

from g1_concordance.models import (
    EnvironmentClass,
    EnvironmentCopyEntry,
    EstateConfig,
    SystemConfig,
)


@dataclass
class DiscoveryResult:
    in_scope_systems: list[SystemConfig] = field(default_factory=list)
    out_of_env_systems: list[SystemConfig] = field(default_factory=list)
    environment_copies: list[EnvironmentCopyEntry] = field(default_factory=list)


def discover_from_estate_config(config: EstateConfig) -> DiscoveryResult:
    """Partition declared systems by environment_class and identify logical-system copies."""
    target_env = config.environment_class
    in_scope: list[SystemConfig] = []
    out_of_env: list[SystemConfig] = []

    for sys_cfg in config.systems:
        if sys_cfg.environment == target_env:
            in_scope.append(sys_cfg)
        else:
            out_of_env.append(sys_cfg)

    primary_by_logical: dict[str, SystemConfig] = {
        s.logical_system.lower(): s for s in in_scope
    }
    copies: list[EnvironmentCopyEntry] = []
    for other in out_of_env:
        primary = primary_by_logical.get(other.logical_system.lower())
        if primary is not None:
            copies.append(
                EnvironmentCopyEntry(
                    logical_system=other.logical_system,
                    primary_system_id=primary.system_id,
                    copy_system_id=other.system_id,
                    copy_environment=other.environment.value,
                )
            )

    in_scope.sort(key=lambda s: s.system_id)
    out_of_env.sort(key=lambda s: s.system_id)
    copies.sort(key=lambda c: (c.logical_system, c.copy_system_id))
    return DiscoveryResult(
        in_scope_systems=in_scope,
        out_of_env_systems=out_of_env,
        environment_copies=copies,
    )


def discover_from_dbt_profiles(
    profiles_path: Path,
    *,
    environment: EnvironmentClass = EnvironmentClass.PRODUCTION,
) -> list[SystemConfig]:
    """Read declared PostgreSQL targets from a dbt profiles.yml (never touches DB)."""
    data = yaml.safe_load(profiles_path.read_text(encoding="utf-8")) or {}
    systems: list[SystemConfig] = []
    for profile_name, profile_cfg in data.items():
        if not isinstance(profile_cfg, dict):
            continue
        outputs = profile_cfg.get("outputs") or {}
        if not isinstance(outputs, dict):
            continue
        for target_name, target in outputs.items():
            if not isinstance(target, dict):
                continue
            if str(target.get("type", "")).lower() != "postgres":
                continue
            schema = str(target.get("schema", "public"))
            systems.append(
                SystemConfig(
                    system_id=f"{profile_name}_{target_name}",
                    logical_system=str(profile_name),
                    environment=environment,
                    dialect="postgres",
                    host=str(target.get("host", "localhost")),
                    port=int(target.get("port", 5432)),
                    database=str(target.get("dbname") or target.get("database") or ""),
                    username=str(target.get("user") or "") or None,
                    in_scope_schemas=[schema],
                    secret_ref=None,  # Passwords are never copied from dbt files into config
                )
            )
    return systems


def discover_from_connection_strings(
    uris: list[tuple[str, str, str]],
    *,
    environment: EnvironmentClass = EnvironmentClass.PRODUCTION,
) -> list[SystemConfig]:
    """Parse (system_id, logical_system, postgres_uri) tuples, stripping embedded passwords."""
    systems: list[SystemConfig] = []
    for system_id, logical_system, uri in uris:
        parsed = urlparse(uri)
        if parsed.scheme.lower() not in {"postgres", "postgresql"}:
            continue
        systems.append(
            SystemConfig(
                system_id=system_id,
                logical_system=logical_system,
                environment=environment,
                dialect="postgres",
                host=parsed.hostname or "localhost",
                port=parsed.port or 5432,
                database=(parsed.path or "").lstrip("/"),
                username=parsed.username,
                in_scope_schemas=["public"],
                secret_ref=None,  # Never persist embedded URI passwords
            )
        )
    return systems
