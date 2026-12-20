"""Canonical type normalization, token extraction, and boilerplate classification."""

from __future__ import annotations

import re

from g1_concordance.models import CanonicalType, FieldRecord, MatchingConfig

_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SPLIT_RE = re.compile(r"[^a-zA-Z0-9]+")

# Deterministic common enterprise abbreviation dictionary (used in No-AI and AI modes)
DETERMINISTIC_ABBREVIATIONS: dict[str, str] = {
    "acct": "account",
    "addr": "address",
    "amt": "amount",
    "auth": "authorization",
    "cat": "category",
    "cd": "code",
    "cnt": "count",
    "co": "company",
    "comp": "company",
    "cust": "customer",
    "curr": "currency",
    "ccy": "currency",
    "desc": "description",
    "dept": "department",
    "dob": "date_of_birth",
    "doc": "document",
    "dt": "date",
    "eff": "effective",
    "emp": "employee",
    "exp": "expiration",
    "fn": "first_name",
    "fname": "first_name",
    "grp": "group",
    "id": "identifier",
    "ident": "identifier",
    "ind": "indicator",
    "inv": "invoice",
    "ln": "last_name",
    "lname": "last_name",
    "loc": "location",
    "mndt": "mandate",
    "msg": "message",
    "nbr": "number",
    "nm": "name",
    "no": "number",
    "num": "number",
    "org": "organization",
    "pct": "percent",
    "ph": "phone",
    "pk": "primary_key",
    "pmt": "payment",
    "princ": "principal",
    "prod": "product",
    "qty": "quantity",
    "ref": "reference",
    "req": "request",
    "sess": "session",
    "src": "source",
    "stat": "status",
    "sts": "status",
    "svc": "service",
    "sys": "system",
    "tel": "phone",
    "tgt": "target",
    "ts": "timestamp",
    "txn": "transaction",
    "tx": "transaction",
    "typ": "type",
    "usr": "user",
    "val": "value",
    "ver": "version",
}

_PLURAL_EXCEPTIONS = {
    "status": "status",
    "address": "address",
    "business": "business",
    "access": "access",
    "class": "class",
    "process": "process",
}


def singularize_token(token: str) -> str:
    t = token.lower()
    if t in _PLURAL_EXCEPTIONS or len(t) <= 3:
        return t
    if t.endswith("ies") and len(t) > 4:
        return t[:-3] + "y"
    if t.endswith("ses") and len(t) > 4:
        return t[:-2]
    if t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def tokenize_identifier(
    name: str, extra_abbreviations: dict[str, str] | None = None
) -> list[str]:
    """Split snake_case/camelCase identifier into normalized, expanded tokens."""
    expanded = _CAMEL_RE.sub("_", name)
    raw_tokens = [tok.lower() for tok in _SPLIT_RE.split(expanded) if tok]
    result: list[str] = []
    for tok in raw_tokens:
        if extra_abbreviations and tok in extra_abbreviations:
            mapped = extra_abbreviations[tok].lower()
            for sub in _SPLIT_RE.split(mapped):
                if sub:
                    result.append(singularize_token(sub))
            continue
        if tok in DETERMINISTIC_ABBREVIATIONS:
            mapped = DETERMINISTIC_ABBREVIATIONS[tok]
            for sub in mapped.split("_"):
                result.append(singularize_token(sub))
        else:
            result.append(singularize_token(tok))
    return result


def normalize_pg_type(raw_type: str, has_enum: bool = False) -> CanonicalType:
    """Map PostgreSQL / SQL type strings into G1 Concordance's single canonical type system."""
    if has_enum:
        return CanonicalType.ENUM
    t = raw_type.strip().lower()
    if t.endswith("[]") or t.startswith("_") or "array" in t:
        return CanonicalType.ARRAY
    base = t.split("(")[0].strip()
    if base in {
        "smallint",
        "int2",
        "integer",
        "int",
        "int4",
        "bigint",
        "int8",
        "serial",
        "bigserial",
        "smallserial",
    }:
        return CanonicalType.INTEGER
    if base in {
        "numeric",
        "decimal",
        "real",
        "float4",
        "double precision",
        "float8",
        "float",
        "money",
    }:
        return CanonicalType.DECIMAL
    if base in {
        "character varying",
        "varchar",
        "character",
        "char",
        "bpchar",
        "text",
        "citext",
        "name",
        "string",
        "nvarchar",
    }:
        return CanonicalType.STRING
    if base in {"boolean", "bool"}:
        return CanonicalType.BOOLEAN
    if base in {"date"}:
        return CanonicalType.DATE
    if "timestamp" in base or base in {"timestamptz", "datetime", "time", "timetz"}:
        return CanonicalType.TIMESTAMP
    if base in {"uuid"}:
        return CanonicalType.UUID
    if base in {"json", "jsonb"}:
        return CanonicalType.JSON
    if base in {"bytea", "binary", "varbinary", "blob"}:
        return CanonicalType.BINARY
    if base in {"enum", "user-defined"}:
        return CanonicalType.ENUM
    return CanonicalType.OTHER


def is_boilerplate_column(column_name: str, matching_config: MatchingConfig) -> bool:
    """Classify high-frequency structural/audit columns as boilerplate by default.

    Matches:
    1. Exact configured names (`boilerplate_columns` and `boilerplate_exact_patterns`, e.g. `timestamp`)
    2. Configurable audit-timestamp and sequence suffix classes (`boilerplate_suffixes`, e.g. `_at`, `_ts`, `_timestamp`, `_seq`)
    3. Common boolean audit flags (`is_active`, `is_deleted`, `is_enabled`, `is_archived`, `active_flag`, `deleted_flag`)
    """
    norm = column_name.strip().lower()
    boilerplate_set = {c.strip().lower() for c in matching_config.boilerplate_columns}
    if norm in boilerplate_set:
        return True
    exact_patterns = {p.strip().lower() for p in matching_config.boilerplate_exact_patterns}
    if norm in exact_patterns:
        return True
    for suffix in matching_config.boilerplate_suffixes:
        s = suffix.strip().lower()
        if s and len(norm) > len(s) and norm.endswith(s):
            return True
    if norm.endswith("_flag") or norm.startswith("is_") or norm.startswith("has_"):
        if norm in {"is_active", "is_deleted", "is_enabled", "is_archived", "active_flag", "deleted_flag"}:
            return True
    return False


def classify_fields_boilerplate(
    fields: list[FieldRecord], matching_config: MatchingConfig
) -> list[FieldRecord]:
    """Return fields with `is_boilerplate` set according to the boilerplate rule."""
    result: list[FieldRecord] = []
    for f in fields:
        flag = is_boilerplate_column(f.column_name, matching_config)
        if flag != f.is_boilerplate:
            result.append(f.model_copy(update={"is_boilerplate": flag}))
        else:
            result.append(f)
    return result
