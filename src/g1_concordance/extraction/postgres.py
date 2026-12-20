"""PostgreSQL dialect pack: catalog-only read-only enforcement & streaming extraction."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from typing import Any

import psycopg

from g1_concordance.extraction.reachability import open_reachability_endpoint
from g1_concordance.models import (
    CodeSetRecord,
    ConstraintRecord,
    DatasetRecord,
    FieldRecord,
    LineageEdge,
    ProfileSketchRecord,
    SystemConfig,
    urn_codeset,
    urn_dataset,
    urn_field,
    urn_lineage,
)
from g1_concordance.normalization import normalize_pg_type
from g1_concordance.plugins import (
    DialectPack,
    ExtractionBatch,
    ReadOnlyCheckResult,
    register_dialect,
)
from g1_concordance.profiling import compute_postgres_profile_sketches

# Catalog-only privilege queries (NEVER executes a trial write)
_SQL_ROLE_FLAGS = """
SELECT rolsuper, rolbypassrls
FROM pg_catalog.pg_roles
WHERE rolname = current_user
"""

_SQL_SCHEMA_CREATE_PRIVS = """
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY(%s)
  AND has_schema_privilege(current_user, oid, 'CREATE')
"""

_SQL_TABLE_WRITE_PRIVS = """
SELECT n.nspname, c.relname,
       has_table_privilege(current_user, c.oid, 'INSERT') AS can_insert,
       has_table_privilege(current_user, c.oid, 'UPDATE') AS can_update,
       has_table_privilege(current_user, c.oid, 'DELETE') AS can_delete,
       has_table_privilege(current_user, c.oid, 'TRUNCATE') AS can_truncate
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = ANY(%s)
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND (
      has_table_privilege(current_user, c.oid, 'INSERT')
      OR has_table_privilege(current_user, c.oid, 'UPDATE')
      OR has_table_privilege(current_user, c.oid, 'DELETE')
      OR has_table_privilege(current_user, c.oid, 'TRUNCATE')
  )
ORDER BY n.nspname, c.relname
LIMIT 100
"""

_SQL_TABLES_IN_SCOPE = """
SELECT c.oid, n.nspname, c.relname, c.relkind,
       pg_catalog.obj_description(c.oid, 'pg_class') AS comment,
       CASE WHEN c.relkind IN ('v', 'm') THEN pg_catalog.pg_get_viewdef(c.oid, true) ELSE NULL END AS view_sql,
       pg_catalog.pg_get_userbyid(c.relowner) AS owner_name
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = ANY(%s)
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
ORDER BY n.nspname, c.relname
"""

_SQL_COLUMNS_FOR_OIDS = """
SELECT a.attrelid, a.attnum, a.attname,
       pg_catalog.format_type(a.atttypid, a.atttypmod) AS raw_type,
       a.attnotnull,
       pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS default_expr,
       pg_catalog.col_description(a.attrelid, a.attnum) AS comment,
       t.typtype,
       CASE WHEN t.typtype = 'e' THEN (
           SELECT array_agg(e.enumlabel ORDER BY e.enumsortorder)
           FROM pg_catalog.pg_enum e WHERE e.enumtypid = t.oid
       ) ELSE NULL END AS enum_labels,
       CASE WHEN a.atttypid IN (1042, 1043) AND a.atttypmod > 4 THEN a.atttypmod - 4 ELSE NULL END AS max_len,
       CASE WHEN a.atttypid = 1700 AND a.atttypmod > 4 THEN ((a.atttypmod - 4) >> 16) & 65535 ELSE NULL END AS num_prec,
       CASE WHEN a.atttypid = 1700 AND a.atttypmod > 4 THEN (a.atttypmod - 4) & 65535 ELSE NULL END AS num_scale
FROM pg_catalog.pg_attribute a
JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
LEFT JOIN pg_catalog.pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
WHERE a.attrelid = ANY(%s)
  AND a.attnum > 0
  AND NOT a.attisdropped
ORDER BY a.attrelid, a.attnum
"""

_SQL_CONSTRAINTS_FOR_OIDS = """
SELECT con.conrelid, con.conname, con.contype,
       (SELECT array_agg(a.attname ORDER BY u.ord)
        FROM unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord)
        JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = u.attnum) AS cols,
       fn.nspname AS ref_schema,
       fc.relname AS ref_table,
       (SELECT array_agg(a.attname ORDER BY u.ord)
        FROM unnest(con.confkey) WITH ORDINALITY AS u(attnum, ord)
        JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = u.attnum) AS ref_cols,
       CASE WHEN con.contype = 'c' THEN pg_catalog.pg_get_constraintdef(con.oid) ELSE NULL END AS check_clause
FROM pg_catalog.pg_constraint con
LEFT JOIN pg_catalog.pg_class fc ON fc.oid = con.confrelid
LEFT JOIN pg_catalog.pg_namespace fn ON fn.oid = fc.relnamespace
WHERE con.conrelid = ANY(%s)
  AND con.contype IN ('p', 'f', 'u', 'c')
ORDER BY con.conrelid, con.conname
"""

_SQL_VIEW_DEPS_FOR_OIDS = """
SELECT DISTINCT v.oid AS view_oid, dn.nspname AS dep_schema, dc.relname AS dep_table
FROM pg_catalog.pg_class v
JOIN pg_catalog.pg_rewrite r ON r.ev_class = v.oid
JOIN pg_catalog.pg_depend d ON d.objid = r.oid
JOIN pg_catalog.pg_class dc ON dc.oid = d.refobjid
JOIN pg_catalog.pg_namespace dn ON dn.oid = dc.relnamespace
WHERE v.oid = ANY(%s)
  AND v.relkind IN ('v', 'm')
  AND dc.oid != v.oid
  AND dc.relkind IN ('r', 'p', 'v', 'm')
  AND dn.nspname NOT IN ('pg_catalog', 'information_schema')
"""


def _connect_readonly(
    system: SystemConfig, host: str, port: int, password: str | None
) -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=host,
        port=port,
        dbname=system.database,
        user=system.username,
        password=password,
        options="-c default_transaction_read_only=on",
        connect_timeout=10,
        autocommit=False,
    )


def verify_postgres_read_only_catalog(
    conn: psycopg.Connection[Any], in_scope_schemas: list[str]
) -> ReadOnlyCheckResult:
    """Inspect pg_catalog privileges only; refuse write-capable roles on in-scope schemas."""
    schemas = [
        s
        for s in in_scope_schemas
        if s and not s.startswith("pg_temp") and s not in {"pg_catalog", "information_schema"}
    ]
    write_privs: list[str] = []
    with conn.cursor() as cur:
        cur.execute(_SQL_ROLE_FLAGS)
        row = cur.fetchone()
        if row and row[0]:
            write_privs.append("role has SUPERUSER privilege (can write to all in-scope schemas)")

        if schemas:
            cur.execute(_SQL_SCHEMA_CREATE_PRIVS, (schemas,))
            for (schema_name,) in cur.fetchall():
                write_privs.append(f"CREATE on in-scope schema '{schema_name}'")

            cur.execute(_SQL_TABLE_WRITE_PRIVS, (schemas,))
            for nsp, rel, ins, upd, dele, trunc in cur.fetchall():
                grants = [
                    name
                    for name, allowed in (
                        ("INSERT", ins),
                        ("UPDATE", upd),
                        ("DELETE", dele),
                        ("TRUNCATE", trunc),
                    )
                    if allowed
                ]
                write_privs.append(f"{'/'.join(grants)} on {nsp}.{rel}")

    if write_privs:
        return ReadOnlyCheckResult(
            passed=False,
            checked_schemas=schemas,
            write_privileges=write_privs,
            message=(
                f"Account has write privileges in declared in-scope schemas ({len(write_privs)} "
                f"finding(s)); refused unless a named human override is configured."
            ),
        )
    return ReadOnlyCheckResult(
        passed=True,
        checked_schemas=schemas,
        write_privileges=[],
        message="Catalog privilege check passed: strictly read-only on declared in-scope schemas.",
    )


@register_dialect
class PostgresDialectPack(DialectPack):
    """Streaming PostgreSQL system-catalog dialect pack."""

    dialect_name = "postgres"

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        with open_reachability_endpoint(system) as (host, port):
            with _connect_readonly(system, host, port, password) as conn:
                return verify_postgres_read_only_catalog(conn, system.in_scope_schemas)

    def compute_catalog_fingerprint(
        self, system: SystemConfig, password: str | None = None
    ) -> str | None:
        """Compute a lightweight SHA-256 fingerprint of in-scope tables/columns from pg_catalog."""
        schemas = [s for s in system.in_scope_schemas if s]
        if not schemas:
            return None
        with open_reachability_endpoint(system) as (host, port):
            with _connect_readonly(system, host, port, password) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT n.nspname, c.relname, c.relkind, a.attname,
                               pg_catalog.format_type(a.atttypid, a.atttypmod), a.attnotnull
                        FROM pg_catalog.pg_class c
                        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                        LEFT JOIN pg_catalog.pg_attribute a
                          ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                        WHERE n.nspname = ANY(%s)
                          AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                        ORDER BY n.nspname, c.relname, a.attnum
                        """,
                        (schemas,),
                    )
                    rows = cur.fetchall()
        digest = hashlib.sha256()
        for row in rows:
            digest.update("|".join("" if v is None else str(v) for v in row).encode("utf-8"))
            digest.update(b"\n")
        return digest.hexdigest()

    def profile_fields(
        self,
        system: SystemConfig,
        fields: list[FieldRecord],
        password: str | None = None,
    ) -> list[ProfileSketchRecord]:
        """Execute in-database profiling sketches over a read-only PostgreSQL connection."""
        with open_reachability_endpoint(system) as (host, port):
            with _connect_readonly(system, host, port, password) as conn:
                return compute_postgres_profile_sketches(conn, system, fields)

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        relkind_map = {
            "r": "TABLE",
            "p": "PARTITIONED_TABLE",
            "v": "VIEW",
            "m": "MATERIALIZED_VIEW",
            "f": "FOREIGN_TABLE",
        }
        contype_map = {
            "p": "PRIMARY_KEY",
            "f": "FOREIGN_KEY",
            "u": "UNIQUE",
            "c": "CHECK",
        }

        with open_reachability_endpoint(system) as (host, port):
            with _connect_readonly(system, host, port, password) as conn:
                ro = verify_postgres_read_only_catalog(conn, system.in_scope_schemas)
                if not ro.passed and system.read_only_override is None:
                    raise PermissionError(ro.message)

                with conn.cursor() as cur:
                    cur.execute(_SQL_TABLES_IN_SCOPE, (system.in_scope_schemas,))
                    while True:
                        table_rows = cur.fetchmany(system.chunk_size)
                        if not table_rows:
                            break
                        oids = [int(r[0]) for r in table_rows]
                        oid_to_meta: dict[int, tuple[str, str, str]] = {}
                        datasets: list[DatasetRecord] = []
                        col_counts: dict[int, int] = {oid: 0 for oid in oids}

                        for oid, nsp, rel, kind, comment, view_sql, owner in table_rows:
                            ds_urn = urn_dataset(system.system_id, nsp, rel)
                            oid_to_meta[int(oid)] = (ds_urn, nsp, rel)
                            datasets.append(
                                DatasetRecord(
                                    dataset_urn=ds_urn,
                                    system_id=system.system_id,
                                    logical_system=system.logical_system,
                                    environment=system.environment.value,
                                    schema_name=nsp,
                                    table_name=rel,
                                    object_type=relkind_map.get(kind, "TABLE"),
                                    comment=comment,
                                    view_sql=view_sql,
                                    owner=system.owner or owner,
                                    column_count=0,
                                )
                            )

                        # Fetch constraints first to mark PK / FK / UNIQUE flags on columns
                        constraints: list[ConstraintRecord] = []
                        lineage_edges: list[LineageEdge] = []
                        pk_cols: set[tuple[int, str]] = set()
                        fk_cols: set[tuple[int, str]] = set()
                        uq_cols: set[tuple[int, str]] = set()

                        with conn.cursor() as con_cur:
                            con_cur.execute(_SQL_CONSTRAINTS_FOR_OIDS, (oids,))
                            for (
                                conrelid,
                                conname,
                                contype,
                                cols,
                                ref_schema,
                                ref_table,
                                ref_cols,
                                check_clause,
                            ) in con_cur.fetchall():
                                ds_urn, _, _ = oid_to_meta[int(conrelid)]
                                col_list = list(cols or [])
                                ctype = contype_map.get(contype, "OTHER")
                                if ctype == "PRIMARY_KEY":
                                    for c in col_list:
                                        pk_cols.add((int(conrelid), c))
                                elif ctype == "FOREIGN_KEY":
                                    for c in col_list:
                                        fk_cols.add((int(conrelid), c))
                                elif ctype == "UNIQUE":
                                    for c in col_list:
                                        uq_cols.add((int(conrelid), c))

                                ref_ds_urn = (
                                    urn_dataset(system.system_id, ref_schema, ref_table)
                                    if ref_schema and ref_table
                                    else None
                                )
                                constraints.append(
                                    ConstraintRecord(
                                        constraint_urn=f"{ds_urn}:constraint:{conname}",
                                        dataset_urn=ds_urn,
                                        system_id=system.system_id,
                                        constraint_name=conname,
                                        constraint_type=ctype,
                                        columns=col_list,
                                        ref_dataset_urn=ref_ds_urn,
                                        ref_columns=list(ref_cols or []),
                                        check_clause=check_clause,
                                    )
                                )
                                if ctype == "FOREIGN_KEY" and ref_ds_urn:
                                    lineage_edges.append(
                                        LineageEdge(
                                            edge_urn=urn_lineage(ds_urn, ref_ds_urn),
                                            source_urn=ds_urn,
                                            target_urn=ref_ds_urn,
                                            edge_type="FOREIGN_KEY",
                                            weight=1.0,
                                            metadata={
                                                "constraint": conname,
                                                "columns": col_list,
                                                "ref_columns": list(ref_cols or []),
                                            },
                                        )
                                    )

                        # Fetch view dependencies
                        with conn.cursor() as dep_cur:
                            dep_cur.execute(_SQL_VIEW_DEPS_FOR_OIDS, (oids,))
                            for view_oid, dep_schema, dep_table in dep_cur.fetchall():
                                view_urn, _, _ = oid_to_meta[int(view_oid)]
                                target_urn = urn_dataset(system.system_id, dep_schema, dep_table)
                                lineage_edges.append(
                                    LineageEdge(
                                        edge_urn=urn_lineage(view_urn, target_urn),
                                        source_urn=view_urn,
                                        target_urn=target_urn,
                                        edge_type="VIEW_DEPENDENCY",
                                        weight=1.0,
                                    )
                                )

                        # Fetch columns and enums
                        fields: list[FieldRecord] = []
                        codesets: list[CodeSetRecord] = []
                        with conn.cursor() as col_cur:
                            col_cur.execute(_SQL_COLUMNS_FOR_OIDS, (oids,))
                            for (
                                attrelid,
                                attnum,
                                attname,
                                raw_type,
                                attnotnull,
                                default_expr,
                                comment,
                                typtype,
                                enum_labels,
                                max_len,
                                num_prec,
                                num_scale,
                            ) in col_cur.fetchall():
                                oid_int = int(attrelid)
                                ds_urn, nsp, rel = oid_to_meta[oid_int]
                                col_counts[oid_int] = col_counts.get(oid_int, 0) + 1
                                enums = list(enum_labels or [])
                                f_urn = urn_field(system.system_id, nsp, rel, attname)
                                fields.append(
                                    FieldRecord(
                                        field_urn=f_urn,
                                        dataset_urn=ds_urn,
                                        system_id=system.system_id,
                                        schema_name=nsp,
                                        table_name=rel,
                                        column_name=attname,
                                        ordinal_position=int(attnum),
                                        raw_type=raw_type,
                                        canonical_type=normalize_pg_type(
                                            raw_type, has_enum=(typtype == "e" or bool(enums))
                                        ),
                                        max_length=max_len,
                                        numeric_precision=num_prec,
                                        numeric_scale=num_scale,
                                        nullable=not bool(attnotnull),
                                        is_primary_key=(oid_int, attname) in pk_cols,
                                        is_foreign_key=(oid_int, attname) in fk_cols,
                                        is_unique=(oid_int, attname) in uq_cols,
                                        default_expr=default_expr,
                                        comment=comment,
                                        enum_values=enums,
                                    )
                                )
                                if enums:
                                    codesets.append(
                                        CodeSetRecord(
                                            codeset_urn=urn_codeset(
                                                system.system_id, nsp, rel, attname
                                            ),
                                            field_urn=f_urn,
                                            system_id=system.system_id,
                                            name=raw_type,
                                            values=enums,
                                            source_kind="ENUM",
                                        )
                                    )

                        # Update column_count on datasets
                        ds_with_counts = [
                            d.model_copy(
                                update={"column_count": col_counts.get(oids[idx], 0)}
                            )
                            for idx, d in enumerate(datasets)
                        ]
                        yield ExtractionBatch(
                            datasets=ds_with_counts,
                            fields=fields,
                            constraints=constraints,
                            codesets=codesets,
                            lineage_edges=lineage_edges,
                        )
