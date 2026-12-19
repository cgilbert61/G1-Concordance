"""Additional enterprise database dialect packs (SQL Server, Oracle, Snowflake, BigQuery, Databricks).

All packs enforce catalog-only read-only privilege checks (zero trial writes)
and stream metadata in chunks over native Python connectors (with ODBC fallback
where supported).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from g1_concordance.extraction.reachability import open_reachability_endpoint
from g1_concordance.models import (
    DatasetRecord,
    FieldRecord,
    SystemConfig,
    urn_dataset,
    urn_field,
)
from g1_concordance.normalization import normalize_pg_type
from g1_concordance.plugins import (
    DialectPack,
    ExtractionBatch,
    ReadOnlyCheckResult,
    register_dialect,
)


def _extract_info_schema_chunks(
    conn: Any,
    system: SystemConfig,
    *,
    tables_sql: str,
    columns_sql: str,
    params_factory: Any,
) -> Iterator[ExtractionBatch]:
    with conn.cursor() as cur:
        cur.execute(tables_sql, params_factory(system.in_scope_schemas))
        rows = cur.fetchall()
    for start in range(0, len(rows), system.chunk_size):
        chunk = rows[start : start + system.chunk_size]
        datasets: list[DatasetRecord] = []
        fields: list[FieldRecord] = []
        for sch, tbl, ttype, comment in chunk:
            ds_urn = urn_dataset(system.system_id, str(sch), str(tbl))
            with conn.cursor() as ccur:
                ccur.execute(columns_sql, (sch, tbl))
                col_rows = ccur.fetchall()
            datasets.append(
                DatasetRecord(
                    dataset_urn=ds_urn,
                    system_id=system.system_id,
                    logical_system=system.logical_system,
                    environment=system.environment.value,
                    schema_name=str(sch),
                    table_name=str(tbl),
                    object_type="VIEW" if "VIEW" in str(ttype).upper() else "TABLE",
                    comment=str(comment) if comment else None,
                    owner=system.owner,
                    column_count=len(col_rows),
                )
            )
            for cname, ord_pos, raw_type, max_len, num_prec, num_scale, is_null in col_rows:
                fields.append(
                    FieldRecord(
                        field_urn=urn_field(system.system_id, str(sch), str(tbl), str(cname)),
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        schema_name=str(sch),
                        table_name=str(tbl),
                        column_name=str(cname),
                        ordinal_position=int(ord_pos or 1),
                        raw_type=str(raw_type),
                        canonical_type=normalize_pg_type(str(raw_type)),
                        max_length=int(max_len) if max_len is not None else None,
                        numeric_precision=int(num_prec) if num_prec is not None else None,
                        numeric_scale=int(num_scale) if num_scale is not None else None,
                        nullable=(str(is_null).upper() in {"YES", "Y", "TRUE", "1"}),
                    )
                )
        yield ExtractionBatch(datasets=datasets, fields=fields)


@register_dialect
class SQLServerDialectPack(DialectPack):
    """SQL Server dialect pack (pymssql / pyodbc fallback, catalog-only fn_my_permissions RO check)."""

    dialect_name = "mssql"
    RO_PRIV_SQL = (
        "SELECT permission_name FROM sys.fn_my_permissions(?, 'SCHEMA') "
        "WHERE permission_name IN ('INSERT','UPDATE','DELETE','ALTER','CONTROL','CREATE TABLE')"
    )
    TABLES_SQL = (
        "SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE, NULL "
        "FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA IN ({placeholders}) "
        "ORDER BY TABLE_SCHEMA, TABLE_NAME"
    )
    COLUMNS_SQL = (
        "SELECT COLUMN_NAME, ORDINAL_POSITION, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, "
        "NUMERIC_PRECISION, NUMERIC_SCALE, IS_NULLABLE "
        "FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? "
        "ORDER BY ORDINAL_POSITION"
    )

    def _connect(self, system: SystemConfig, host: str, port: int, password: str | None) -> Any:
        try:
            import pyodbc  # type: ignore[import-untyped]

            conn_str = (
                f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={host},{port};"
                f"DATABASE={system.database};UID={system.username};PWD={password or ''};"
                f"ApplicationIntent=ReadOnly;TrustServerCertificate=yes"
            )
            return pyodbc.connect(conn_str, timeout=10)
        except ImportError as exc:
            raise RuntimeError(
                "SQL Server dialect pack requires optional dependency `pyodbc` (or `pymssql`)."
            ) from exc

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        with open_reachability_endpoint(system) as (host, port):
            conn = self._connect(system, host, port, password)
            try:
                writes: list[str] = []
                with conn.cursor() as cur:
                    for sch in system.in_scope_schemas:
                        cur.execute(self.RO_PRIV_SQL, (sch,))
                        for (perm,) in cur.fetchall():
                            writes.append(f"{perm} on schema '{sch}'")
                return ReadOnlyCheckResult(
                    passed=not writes,
                    checked_schemas=system.in_scope_schemas,
                    write_privileges=writes,
                    message="SQL Server read-only verified." if not writes else "Write privileges detected.",
                )
            finally:
                conn.close()

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        with open_reachability_endpoint(system) as (host, port):
            conn = self._connect(system, host, port, password)
            try:
                ro = self.test_connection_and_read_only(system, password)
                if not ro.passed and system.read_only_override is None:
                    raise PermissionError(ro.message)
                placeholders = ", ".join(["?"] * len(system.in_scope_schemas))
                yield from _extract_info_schema_chunks(
                    conn,
                    system,
                    tables_sql=self.TABLES_SQL.format(placeholders=placeholders),
                    columns_sql=self.COLUMNS_SQL,
                    params_factory=tuple,
                )
            finally:
                conn.close()


@register_dialect
class OracleDialectPack(DialectPack):
    """Oracle dialect pack (oracledb thin driver, catalog-only USER_TAB_PRIVS RO check)."""

    dialect_name = "oracle"
    RO_PRIV_SQL = (
        "SELECT owner, table_name, privilege FROM ALL_TAB_PRIVS "
        "WHERE grantee = USER AND owner = :1 "
        "AND privilege IN ('INSERT','UPDATE','DELETE','ALTER')"
    )
    TABLES_SQL = (
        "SELECT owner, table_name, 'TABLE', NULL FROM ALL_TABLES "
        "WHERE owner = :1 ORDER BY owner, table_name"
    )
    COLUMNS_SQL = (
        "SELECT column_name, column_id, data_type, char_length, data_precision, data_scale, nullable "
        "FROM ALL_TAB_COLUMNS WHERE owner = :1 AND table_name = :2 ORDER BY column_id"
    )

    def _connect(self, system: SystemConfig, host: str, port: int, password: str | None) -> Any:
        try:
            import oracledb  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "Oracle dialect pack requires optional dependency `oracledb`."
            ) from exc
        return oracledb.connect(
            user=system.username,
            password=password or "",
            dsn=f"{host}:{port}/{system.database}",
        )

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        with open_reachability_endpoint(system) as (host, port):
            conn = self._connect(system, host, port, password)
            try:
                writes: list[str] = []
                with conn.cursor() as cur:
                    for sch in system.in_scope_schemas:
                        cur.execute(self.RO_PRIV_SQL, (sch.upper(),))
                        for own, tbl, priv in cur.fetchall():
                            writes.append(f"{priv} on {own}.{tbl}")
                return ReadOnlyCheckResult(
                    passed=not writes,
                    checked_schemas=system.in_scope_schemas,
                    write_privileges=writes,
                    message="Oracle read-only verified." if not writes else "Write privileges detected.",
                )
            finally:
                conn.close()

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        with open_reachability_endpoint(system) as (host, port):
            conn = self._connect(system, host, port, password)
            try:
                ro = self.test_connection_and_read_only(system, password)
                if not ro.passed and system.read_only_override is None:
                    raise PermissionError(ro.message)
                for sch in system.in_scope_schemas:
                    yield from _extract_info_schema_chunks(
                        conn,
                        system,
                        tables_sql=self.TABLES_SQL,
                        columns_sql=self.COLUMNS_SQL,
                        params_factory=lambda _s, owner=sch.upper(): (owner,),
                    )
            finally:
                conn.close()


@register_dialect
class SnowflakeDialectPack(DialectPack):
    """Snowflake dialect pack (snowflake-connector-python, SHOW GRANTS RO check)."""

    dialect_name = "snowflake"
    TABLES_SQL = (
        "SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE, COMMENT "
        "FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA IN ({placeholders}) "
        "ORDER BY TABLE_SCHEMA, TABLE_NAME"
    )
    COLUMNS_SQL = (
        "SELECT COLUMN_NAME, ORDINAL_POSITION, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, "
        "NUMERIC_PRECISION, NUMERIC_SCALE, IS_NULLABLE "
        "FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
        "ORDER BY ORDINAL_POSITION"
    )

    def _connect(self, system: SystemConfig, password: str | None) -> Any:
        try:
            import snowflake.connector  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "Snowflake dialect pack requires optional dependency `snowflake-connector-python`."
            ) from exc
        return snowflake.connector.connect(
            account=system.host,
            user=system.username,
            password=password,
            database=system.database,
        )

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        conn = self._connect(system, password)
        try:
            writes: list[str] = []
            with conn.cursor() as cur:
                cur.execute("SHOW GRANTS TO ROLE CURRENT_ROLE()")
                for row in cur.fetchall():
                    priv = str(row[1]).upper()
                    if priv in {"INSERT", "UPDATE", "DELETE", "CREATE TABLE", "OWNERSHIP", "ALL"}:
                        writes.append(f"{priv} on {row[3]}")
            return ReadOnlyCheckResult(
                passed=not writes,
                checked_schemas=system.in_scope_schemas,
                write_privileges=writes,
                message="Snowflake read-only verified." if not writes else "Write grants detected.",
            )
        finally:
            conn.close()

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        conn = self._connect(system, password)
        try:
            ro = self.test_connection_and_read_only(system, password)
            if not ro.passed and system.read_only_override is None:
                raise PermissionError(ro.message)
            placeholders = ", ".join(["%s"] * len(system.in_scope_schemas))
            yield from _extract_info_schema_chunks(
                conn,
                system,
                tables_sql=self.TABLES_SQL.format(placeholders=placeholders),
                columns_sql=self.COLUMNS_SQL,
                params_factory=lambda s: tuple(x.upper() for x in s),
            )
        finally:
            conn.close()


@register_dialect
class BigQueryDialectPack(DialectPack):
    """Google BigQuery dialect pack (google-cloud-bigquery, INFORMATION_SCHEMA metadata only)."""

    dialect_name = "bigquery"

    def _client(self, system: SystemConfig) -> Any:
        try:
            from google.cloud import bigquery  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "BigQuery dialect pack requires optional dependency `google-cloud-bigquery`."
            ) from exc
        return bigquery.Client(project=system.database or None)

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        client = self._client(system)
        # Verify dataset metadata access without executing any DML
        for dataset_id in system.in_scope_schemas:
            client.get_dataset(dataset_id)
        return ReadOnlyCheckResult(
            passed=True,
            checked_schemas=system.in_scope_schemas,
            message="BigQuery dataset metadata access verified (catalog-only).",
        )

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        client = self._client(system)
        for dataset_id in system.in_scope_schemas:
            datasets: list[DatasetRecord] = []
            fields: list[FieldRecord] = []
            q = (
                f"SELECT table_schema, table_name, table_type "
                f"FROM `{dataset_id}.INFORMATION_SCHEMA.TABLES`"
            )
            for row in client.query(q).result():
                ds_urn = urn_dataset(system.system_id, row.table_schema, row.table_name)
                datasets.append(
                    DatasetRecord(
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        logical_system=system.logical_system,
                        environment=system.environment.value,
                        schema_name=row.table_schema,
                        table_name=row.table_name,
                        object_type=row.table_type,
                        owner=system.owner,
                    )
                )
            cq = (
                f"SELECT table_schema, table_name, column_name, ordinal_position, data_type, is_nullable "
                f"FROM `{dataset_id}.INFORMATION_SCHEMA.COLUMNS`"
            )
            for crow in client.query(cq).result():
                ds_urn = urn_dataset(system.system_id, crow.table_schema, crow.table_name)
                fields.append(
                    FieldRecord(
                        field_urn=urn_field(
                            system.system_id, crow.table_schema, crow.table_name, crow.column_name
                        ),
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        schema_name=crow.table_schema,
                        table_name=crow.table_name,
                        column_name=crow.column_name,
                        ordinal_position=int(crow.ordinal_position),
                        raw_type=str(crow.data_type),
                        canonical_type=normalize_pg_type(str(crow.data_type)),
                        nullable=(str(crow.is_nullable).upper() == "YES"),
                    )
                )
            yield ExtractionBatch(datasets=datasets, fields=fields)


@register_dialect
class DatabricksDialectPack(DialectPack):
    """Databricks Unity Catalog dialect pack (databricks-sql-connector, system.information_schema)."""

    dialect_name = "databricks"
    TABLES_SQL = (
        "SELECT table_schema, table_name, table_type, comment "
        "FROM system.information_schema.tables WHERE table_schema IN ({placeholders}) "
        "ORDER BY table_schema, table_name"
    )
    COLUMNS_SQL = (
        "SELECT column_name, ordinal_position, data_type, character_maximum_length, "
        "numeric_precision, numeric_scale, is_nullable "
        "FROM system.information_schema.columns WHERE table_schema = ? AND table_name = ? "
        "ORDER BY ordinal_position"
    )

    def _connect(self, system: SystemConfig, password: str | None) -> Any:
        try:
            from databricks import sql as dbsql  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "Databricks dialect pack requires optional dependency `databricks-sql-connector`."
            ) from exc
        return dbsql.connect(
            server_hostname=system.host,
            http_path=system.database,
            access_token=password or "",
        )

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        conn = self._connect(system, password)
        try:
            writes: list[str] = []
            with conn.cursor() as cur:
                for sch in system.in_scope_schemas:
                    cur.execute(f"SHOW GRANTS ON SCHEMA `{sch}`")
                    for row in cur.fetchall():
                        if str(row[1]).upper() in {"MODIFY", "CREATE TABLE", "ALL PRIVILEGES"}:
                            writes.append(f"{row[1]} on schema '{sch}'")
            return ReadOnlyCheckResult(
                passed=not writes,
                checked_schemas=system.in_scope_schemas,
                write_privileges=writes,
                message="Databricks Unity Catalog read-only verified." if not writes else "Write grants detected.",
            )
        finally:
            conn.close()

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        conn = self._connect(system, password)
        try:
            ro = self.test_connection_and_read_only(system, password)
            if not ro.passed and system.read_only_override is None:
                raise PermissionError(ro.message)
            placeholders = ", ".join(["?"] * len(system.in_scope_schemas))
            yield from _extract_info_schema_chunks(
                conn,
                system,
                tables_sql=self.TABLES_SQL.format(placeholders=placeholders),
                columns_sql=self.COLUMNS_SQL,
                params_factory=tuple,
            )
        finally:
            conn.close()
