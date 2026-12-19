"""In-database profiling sketches (aggregates + keyed-hash MinHash overlap).

Records never move; only sketches meet. Enabled explicitly per system.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from g1_concordance.models import FieldRecord, ProfileSketchRecord, SystemConfig

DEFAULT_MINHASH_SEEDS = tuple(range(1, 33))  # 32 deterministic keyed-hash permutations


def _keyed_hash32(value: str, seed: int) -> int:
    digest = hashlib.blake2b(f"{seed}:{value}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big")


def compute_minhash_from_values(
    values: list[str], seeds: tuple[int, ...] = DEFAULT_MINHASH_SEEDS
) -> list[int]:
    """Compute a deterministic keyed-hash MinHash signature (never retains raw values)."""
    clean = [v.strip().lower() for v in values if v is not None and str(v).strip() != ""]
    if not clean:
        return []
    return [min(_keyed_hash32(v, s) for v in clean) for s in seeds]


def jaccard_from_minhash(sig_a: list[int], sig_b: list[int]) -> float:
    if not sig_a or not sig_b or len(sig_a) != len(sig_b):
        return 0.0
    matches = sum(1 for a, b in zip(sig_a, sig_b, strict=True) if a == b)
    return round(matches / len(sig_a), 6)


def compute_synthetic_profile_sketches(
    system: SystemConfig, fields: list[FieldRecord]
) -> list[ProfileSketchRecord]:
    """Compute sketches from optional synthetic sample_values without retaining any values."""
    if not system.synthetic_catalog_path:
        return []
    p = Path(system.synthetic_catalog_path)
    if not p.exists():
        return []
    raw = json.loads(p.read_text(encoding="utf-8"))
    val_map: dict[tuple[str, str, str], list[Any]] = {}
    for tbl in raw.get("tables", []):
        sch = str(tbl.get("schema", "public")).lower()
        tname = str(tbl["name"]).lower()
        for col in tbl.get("columns", []):
            if "sample_values" in col:
                val_map[(sch, tname, str(col["name"]).lower())] = list(col["sample_values"])

    sketches: list[ProfileSketchRecord] = []
    for fld in fields:
        if fld.system_id != system.system_id or fld.is_boilerplate:
            continue
        vals = val_map.get(
            (fld.schema_name.lower(), fld.table_name.lower(), fld.column_name.lower())
        )
        if vals is None:
            continue
        non_null = [str(v) for v in vals if v is not None]
        sketches.append(
            ProfileSketchRecord(
                field_urn=fld.field_urn,
                system_id=system.system_id,
                distinct_count=len(set(non_null)),
                null_count=len(vals) - len(non_null),
                row_count=len(vals),
                minhash=compute_minhash_from_values(non_null),
            )
        )
    return sketches


def compute_postgres_profile_sketches(
    conn: Any,
    system: SystemConfig,
    fields: list[FieldRecord],
    *,
    seeds: tuple[int, ...] = DEFAULT_MINHASH_SEEDS[:16],
) -> list[ProfileSketchRecord]:
    """Compute aggregate counts and keyed-hash MinHash INSIDE Postgres (zero rows moved)."""
    from psycopg import sql as pgsql

    sketches: list[ProfileSketchRecord] = []
    with conn.cursor() as cur:
        for fld in fields:
            if fld.system_id != system.system_id or fld.is_boilerplate:
                continue
            mh_exprs = [
                pgsql.SQL("MIN(hashtextextended({col}::text, {seed}))").format(
                    col=pgsql.Identifier(fld.column_name),
                    seed=pgsql.Literal(seed),
                )
                for seed in seeds
            ]
            query = pgsql.SQL(
                "SELECT COUNT(*), COUNT(DISTINCT {col}), COUNT(*) FILTER (WHERE {col} IS NULL), "
                + ", ".join(["{}"] * len(mh_exprs))
                + " FROM {sch}.{tbl}"
            ).format(
                *mh_exprs,
                col=pgsql.Identifier(fld.column_name),
                sch=pgsql.Identifier(fld.schema_name),
                tbl=pgsql.Identifier(fld.table_name),
            )
            cur.execute(query)
            row = cur.fetchone()
            if not row:
                continue
            minhash_vals = [int(v) for v in row[3:] if v is not None]
            sketches.append(
                ProfileSketchRecord(
                    field_urn=fld.field_urn,
                    system_id=system.system_id,
                    row_count=int(row[0] or 0),
                    distinct_count=int(row[1] or 0),
                    null_count=int(row[2] or 0),
                    minhash=minhash_vals,
                )
            )
    return sketches
