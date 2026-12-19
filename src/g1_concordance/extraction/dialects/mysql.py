"""MySQL dialect pack: catalog-only read-only enforcement & streaming information_schema extraction."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from g1_concordance.extraction.reachability import open_reachability_endpoint
from g1_concordance.models import (
    CodeSetRecord,
    ConstraintRecord,
    DatasetRecord,
    FieldRecord,
    LineageEdge,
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

_WRITE_PRIV_TYPES = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "CREATE",
    "DROP",
    "ALTER",
    "SUPER",
    "ALL PRIVILEGES",
)
_ENUM_VAL_RE = re.compile(r"'((?:[^'\\]|\\.|'')*)'")


def _parse_mysql_enum(column_type: str) -> list[str]:
    if not column_type.lower().startswith("enum("):
        return []
    return [m.replace("''", "'") for m in _ENUM_VAL_RE.findall(column_type)]


def verify_mysql_read_only_catalog(
    conn: Any, in_scope_schemas: list[str]
) -> ReadOnlyCheckResult:
    """Verify MySQL account privileges strictly from catalog views (never trial writes)."""
    write_privs: list[str] = []
    schemas = [s for s in in_scope_schemas if s]
    with conn.cursor() as cur:
        # 1. Global write privileges
        cur.execute(
            """
            SELECT PRIVILEGE_TYPE
            FROM information_schema.USER_PRIVILEGES
            WHERE GRANTEE = CONCAT('''', SUBSTRING_INDEX(CURRENT_USER(), '@', 1), '''@''',
                                   SUBSTRING_INDEX(CURRENT_USER(), '@', -1), '''')
              AND PRIVILEGE_TYPE IN ('INSERT','UPDATE','DELETE','CREATE','DROP','ALTER','SUPER')
            """
        )
        for (priv,) in cur.fetchall():
            write_privs.append(f"GLOBAL {priv}")

        # 2. Schema-level write privileges in declared in-scope schemas
        if schemas:
            placeholders = ", ".join(["%s"] * len(schemas))
            cur.execute(
                f"""
                SELECT TABLE_SCHEMA, PRIVILEGE_TYPE
                FROM information_schema.SCHEMA_PRIVILEGES
                WHERE TABLE_SCHEMA IN ({placeholders})
                  AND PRIVILEGE_TYPE IN ('INSERT','UPDATE','DELETE','CREATE','DROP','ALTER')
                """,
                schemas,
            )
            for sch, priv in cur.fetchall():
                write_privs.append(f"{priv} on schema '{sch}'")

            # 3. Table-level write privileges in declared in-scope schemas
            cur.execute(
                f"""
                SELECT TABLE_SCHEMA, TABLE_NAME, PRIVILEGE_TYPE
                FROM information_schema.TABLE_PRIVILEGES
                WHERE TABLE_SCHEMA IN ({placeholders})
                  AND PRIVILEGE_TYPE IN ('INSERT','UPDATE','DELETE','CREATE','DROP','ALTER')
                LIMIT 100
                """,
                schemas,
            )
            for sch, tbl, priv in cur.fetchall():
                write_privs.append(f"{priv} on {sch}.{tbl}")

    if write_privs:
        return ReadOnlyCheckResult(
            passed=False,
            checked_schemas=schemas,
            write_privileges=write_privs,
            message=(
                f"MySQL account has write privileges in declared in-scope schemas "
                f"({len(write_privs)} finding(s)); refused unless overridden by a named human."
            ),
        )
    return ReadOnlyCheckResult(
        passed=True,
        checked_schemas=schemas,
        write_privileges=[],
        message="MySQL catalog privilege check passed: strictly read-only on declared in-scope schemas.",
    )


@register_dialect
class MySQLDialectPack(DialectPack):
    """Streaming MySQL 8+ catalog dialect pack (PyMySQL driver)."""

    dialect_name = "mysql"

    def _connect(self, system: SystemConfig, host: str, port: int, password: str | None) -> Any:
        try:
            import pymysql  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "MySQL dialect pack requires `pymysql`. Install with `pip install pymysql`."
            ) from exc
        conn = pymysql.connect(
            host=host,
            port=port,
            user=system.username,
            password=password or "",
            database=system.database or None,
            connect_timeout=10,
            autocommit=False,
        )
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
        return conn

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        with open_reachability_endpoint(system) as (host, port):
            conn = self._connect(system, host, port, password)
            try:
                return verify_mysql_read_only_catalog(conn, system.in_scope_schemas)
            finally:
                conn.close()

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        schemas = system.in_scope_schemas or ([system.database] if system.database else [])
        placeholders = ", ".join(["%s"] * len(schemas))

        with open_reachability_endpoint(system) as (host, port):
            conn = self._connect(system, host, port, password)
            try:
                ro = verify_mysql_read_only_catalog(conn, schemas)
                if not ro.passed and system.read_only_override is None:
                    raise PermissionError(ro.message)

                with conn.cursor() as cur:
                    cur.execute(
                        f"""
                        SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE, TABLE_COMMENT
                        FROM information_schema.TABLES
                        WHERE TABLE_SCHEMA IN ({placeholders})
                        ORDER BY TABLE_SCHEMA, TABLE_NAME
                        """,
                        schemas,
                    )
                    all_tables = cur.fetchall()

                for start in range(0, len(all_tables), system.chunk_size):
                    chunk = all_tables[start : start + system.chunk_size]
                    datasets: list[DatasetRecord] = []
                    fields: list[FieldRecord] = []
                    constraints: list[ConstraintRecord] = []
                    codesets: list[CodeSetRecord] = []
                    lineage_edges: list[LineageEdge] = []

                    for sch, tbl, ttype, comment in chunk:
                        ds_urn = urn_dataset(system.system_id, sch, tbl)
                        with conn.cursor() as ccur:
                            ccur.execute(
                                """
                                SELECT COLUMN_NAME, ORDINAL_POSITION, DATA_TYPE, COLUMN_TYPE,
                                       CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, NUMERIC_SCALE,
                                       IS_NULLABLE, COLUMN_KEY, COLUMN_DEFAULT, COLUMN_COMMENT
                                FROM information_schema.COLUMNS
                                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
                                ORDER BY ORDINAL_POSITION
                                """,
                                (sch, tbl),
                            )
                            col_rows = ccur.fetchall()

                            ccur.execute(
                                """
                                SELECT CONSTRAINT_NAME, COLUMN_NAME,
                                       REFERENCED_TABLE_SCHEMA, REFERENCED_TABLE_NAME,
                                       REFERENCED_COLUMN_NAME
                                FROM information_schema.KEY_COLUMN_USAGE
                                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
                                  AND REFERENCED_TABLE_NAME IS NOT NULL
                                """,
                                (sch, tbl),
                            )
                            fk_rows = ccur.fetchall()

                        fk_cols = {r[1] for r in fk_rows}
                        datasets.append(
                            DatasetRecord(
                                dataset_urn=ds_urn,
                                system_id=system.system_id,
                                logical_system=system.logical_system,
                                environment=system.environment.value,
                                schema_name=sch,
                                table_name=tbl,
                                object_type="VIEW" if "VIEW" in str(ttype).upper() else "TABLE",
                                comment=comment or None,
                                owner=system.owner,
                                column_count=len(col_rows),
                            )
                        )
                        for (
                            cname,
                            ord_pos,
                            data_type,
                            col_type,
                            max_len,
                            num_prec,
                            num_scale,
                            is_null,
                            col_key,
                            col_def,
                            col_comment,
                        ) in col_rows:
                            enums = _parse_mysql_enum(str(col_type or ""))
                            f_urn = urn_field(system.system_id, sch, tbl, cname)
                            fields.append(
                                FieldRecord(
                                    field_urn=f_urn,
                                    dataset_urn=ds_urn,
                                    system_id=system.system_id,
                                    schema_name=sch,
                                    table_name=tbl,
                                    column_name=cname,
                                    ordinal_position=int(ord_pos),
                                    raw_type=str(col_type or data_type),
                                    canonical_type=normalize_pg_type(
                                        str(data_type), has_enum=bool(enums)
                                    ),
                                    max_length=int(max_len) if max_len is not None else None,
                                    numeric_precision=(
                                        int(num_prec) if num_prec is not None else None
                                    ),
                                    numeric_scale=(
                                        int(num_scale) if num_scale is not None else None
                                    ),
                                    nullable=(str(is_null).upper() == "YES"),
                                    is_primary_key=(str(col_key).upper() == "PRI"),
                                    is_foreign_key=(cname in fk_cols),
                                    is_unique=(str(col_key).upper() in {"PRI", "UNI"}),
                                    default_expr=str(col_def) if col_def is not None else None,
                                    comment=col_comment or None,
                                    enum_values=enums,
                                )
                            )
                            if enums:
                                codesets.append(
                                    CodeSetRecord(
                                        codeset_urn=urn_codeset(system.system_id, sch, tbl, cname),
                                        field_urn=f_urn,
                                        system_id=system.system_id,
                                        name=f"{tbl}_{cname}_enum",
                                        values=enums,
                                        source_kind="ENUM",
                                    )
                                )
                        for con_name, col_n, ref_sch, ref_tbl, ref_col in fk_rows:
                            ref_urn = urn_dataset(system.system_id, ref_sch, ref_tbl)
                            constraints.append(
                                ConstraintRecord(
                                    constraint_urn=f"{ds_urn}:constraint:{con_name}",
                                    dataset_urn=ds_urn,
                                    system_id=system.system_id,
                                    constraint_name=con_name,
                                    constraint_type="FOREIGN_KEY",
                                    columns=[col_n],
                                    ref_dataset_urn=ref_urn,
                                    ref_columns=[ref_col],
                                )
                            )
                            lineage_edges.append(
                                LineageEdge(
                                    edge_urn=urn_lineage(ds_urn, ref_urn),
                                    source_urn=ds_urn,
                                    target_urn=ref_urn,
                                    edge_type="FOREIGN_KEY",
                                    weight=1.0,
                                )
                            )

                    yield ExtractionBatch(
                        datasets=datasets,
                        fields=fields,
                        constraints=constraints,
                        codesets=codesets,
                        lineage_edges=lineage_edges,
                    )
            finally:
                conn.close()
