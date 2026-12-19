"""Estate configuration loading, CSV bulk import, and deterministic config hashing."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import yaml

from g1_concordance.models import (
    EnvironmentClass,
    EstateConfig,
    ReadOnlyOverride,
    SystemConfig,
)
from g1_concordance.security.jcs import jcs_dumps_bytes


def load_estate_config(path: Path) -> EstateConfig:
    """Load and validate an estate configuration from YAML or JSON."""
    text = path.read_text(encoding="utf-8")
    raw: dict[str, Any] = (
        json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    )
    return EstateConfig.model_validate(raw)


def save_estate_config(config: EstateConfig, path: Path) -> None:
    """Persist an estate configuration to YAML (never contains plaintext secrets)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = config.model_dump(mode="json")
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def compute_config_hash(config: EstateConfig) -> str:
    """Deterministic SHA-256 hash of canonicalized estate configuration."""
    return hashlib.sha256(jcs_dumps_bytes(config.model_dump(mode="json"))).hexdigest()


def parse_systems_csv(csv_text: str) -> list[SystemConfig]:
    """Parse bulk-imported systems from CSV.

    Expected columns:
    system_id,logical_system,environment,dialect,host,port,database,username,in_scope_schemas,secret_ref,owner
    """
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    systems: list[SystemConfig] = []
    for idx, row in enumerate(reader, start=2):
        sys_id = (row.get("system_id") or "").strip()
        logical = (row.get("logical_system") or "").strip()
        if not sys_id or not logical:
            raise ValueError(f"CSV row {idx} missing required system_id or logical_system")
        env_raw = (row.get("environment") or "production").strip().lower()
        schemas_raw = (row.get("in_scope_schemas") or "public").strip()
        schemas = [s.strip() for s in schemas_raw.replace(";", ",").split(",") if s.strip()]
        override: ReadOnlyOverride | None = None
        override_by = (row.get("read_only_override_by") or "").strip()
        override_reason = (row.get("read_only_override_reason") or "").strip()
        if override_by and override_reason:
            override = ReadOnlyOverride(approved_by=override_by, reason=override_reason)
        systems.append(
            SystemConfig(
                system_id=sys_id,
                logical_system=logical,
                environment=EnvironmentClass(env_raw),
                dialect=(row.get("dialect") or "postgres").strip().lower(),
                host=(row.get("host") or "localhost").strip(),
                port=int((row.get("port") or "5432").strip()),
                database=(row.get("database") or "").strip(),
                username=(row.get("username") or "").strip() or None,
                in_scope_schemas=schemas or ["public"],
                secret_ref=(row.get("secret_ref") or "").strip() or None,
                owner=(row.get("owner") or "").strip() or None,
                read_only_override=override,
            )
        )
    return systems
