# Dialect & Connector Support Matrix

Per G1 Concordance engineering standards (§7), database dialect packs are tested in CI against live containerized fixture databases where container images exist, and all packs enforce catalog-only read-only privilege checks (zero trial writes).

| Dialect / Source | Pack / Connector Class | Driver / Transport | Tested Versions / Mode | Read-Only Enforcement Method | Phase |
| :--- | :--- | :--- | :--- | :--- | :--- |
| PostgreSQL | `PostgresDialectPack` | `psycopg` v3 (`default_transaction_read_only=on`) | **PostgreSQL 15**, **PostgreSQL 16** (live Docker CI) | Catalog-only (`pg_roles`, `has_schema_privilege`, `has_table_privilege`) | Phase 1 |
| MySQL | `MySQLDialectPack` | `pymysql` (`SET SESSION TRANSACTION READ ONLY`) | **MySQL 8.0** (live Docker CI) | Catalog-only (`information_schema.USER/SCHEMA/TABLE_PRIVILEGES`) | Phase 2 |
| SQL Server | `SQLServerDialectPack` | `pyodbc` (`ApplicationIntent=ReadOnly`) | SQL Server 2019 / 2022 (`INFORMATION_SCHEMA`) | Catalog-only (`sys.fn_my_permissions`) | Phase 2 |
| Oracle | `OracleDialectPack` | `oracledb` thin driver | Oracle 19c / 23ai (`ALL_TABLES`, `ALL_TAB_COLUMNS`) | Catalog-only (`ALL_TAB_PRIVS`) | Phase 2 |
| Snowflake | `SnowflakeDialectPack` | `snowflake-connector-python` | Snowflake `INFORMATION_SCHEMA` | Catalog-only (`SHOW GRANTS TO ROLE CURRENT_ROLE()`) | Phase 2 |
| BigQuery | `BigQueryDialectPack` | `google-cloud-bigquery` | BigQuery `INFORMATION_SCHEMA` | Dataset metadata API + read-only `INFORMATION_SCHEMA` | Phase 2 |
| Databricks | `DatabricksDialectPack` | `databricks-sql-connector` | Unity Catalog `system.information_schema` | Catalog-only (`SHOW GRANTS ON SCHEMA`) | Phase 2 |
| Synthetic / Offline JSON | `SyntheticDialectPack` | Built-in JSON reader | Bundled sample estate & ground-truth fixture | Read-only file inspection | Phase 1 |

---
G1163RT Security Labs · ops@g1163rt.ai
