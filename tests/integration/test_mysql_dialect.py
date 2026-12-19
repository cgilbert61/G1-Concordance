"""Live containerized MySQL 8.0 dialect pack & catalog-only read-only enforcement tests."""

from __future__ import annotations

import os

import pymysql
import pytest

from g1_concordance.extraction.dialects import MySQLDialectPack
from g1_concordance.models import EnvironmentClass, ReadOnlyOverride, SystemConfig

MYSQL_HOST = os.environ.get("G1C_TEST_MYSQL_HOST")
MYSQL_PORT = int(os.environ.get("G1C_TEST_MYSQL_PORT", "3306"))
MYSQL_ROOT_PW = os.environ.get("G1C_TEST_MYSQL_ROOT_PASSWORD")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (MYSQL_HOST and MYSQL_ROOT_PW), reason="MySQL fixture env vars not set"),
]


@pytest.fixture(scope="module")
def mysql_fixture() -> dict[str, str | int]:
    assert MYSQL_HOST and MYSQL_ROOT_PW
    conn = pymysql.connect(
        host=MYSQL_HOST, port=MYSQL_PORT, user="root", password=MYSQL_ROOT_PW, autocommit=True
    )
    try:
        with conn.cursor() as cur:
            cur.execute("DROP DATABASE IF EXISTS g1c_mysql_erp;")
            cur.execute("CREATE DATABASE g1c_mysql_erp;")
            cur.execute(
                """
                CREATE TABLE g1c_mysql_erp.customers (
                    customer_id BIGINT PRIMARY KEY,
                    email_addr VARCHAR(120) NOT NULL UNIQUE,
                    cust_status ENUM('ACTIVE', 'CLOSED') NOT NULL
                ) COMMENT='Customer master table';
                """
            )
            cur.execute(
                """
                CREATE TABLE g1c_mysql_erp.orders (
                    order_id BIGINT PRIMARY KEY,
                    customer_id BIGINT NOT NULL,
                    total_amt DECIMAL(12, 2) NOT NULL,
                    CONSTRAINT fk_orders_cust FOREIGN KEY (customer_id)
                        REFERENCES g1c_mysql_erp.customers(customer_id)
                );
                """
            )
            cur.execute("CREATE USER IF NOT EXISTS 'g1c_ro'@'%' IDENTIFIED BY 'ro_test_pw';")
            cur.execute("CREATE USER IF NOT EXISTS 'g1c_rw'@'%' IDENTIFIED BY 'rw_test_pw';")
            cur.execute("REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'g1c_ro'@'%';")
            cur.execute("GRANT SELECT ON g1c_mysql_erp.* TO 'g1c_ro'@'%';")
            cur.execute("GRANT SELECT, INSERT, UPDATE ON g1c_mysql_erp.* TO 'g1c_rw'@'%';")
            cur.execute("FLUSH PRIVILEGES;")
    finally:
        conn.close()
    return {"host": MYSQL_HOST, "port": MYSQL_PORT, "database": "g1c_mysql_erp"}


def test_mysql_ro_user_passes_and_streams_catalog(mysql_fixture: dict[str, str | int]) -> None:
    sys_cfg = SystemConfig(
        system_id="mysql_erp_prod",
        logical_system="erp",
        environment=EnvironmentClass.PRODUCTION,
        dialect="mysql",
        host=str(mysql_fixture["host"]),
        port=int(mysql_fixture["port"]),
        database=str(mysql_fixture["database"]),
        username="g1c_ro",
        in_scope_schemas=["g1c_mysql_erp"],
    )
    pack = MySQLDialectPack()
    ro = pack.test_connection_and_read_only(sys_cfg, password="ro_test_pw")
    assert ro.passed is True, ro.message

    batches = list(pack.extract_chunks(sys_cfg, password="ro_test_pw"))
    datasets = [d for b in batches for d in b.datasets]
    fields = [f for b in batches for f in b.fields]
    codesets = [cs for b in batches for cs in b.codesets]
    lineage = [e for b in batches for e in b.lineage_edges]

    assert {d.table_name for d in datasets} == {"customers", "orders"}
    assert any(f.column_name == "email_addr" and f.max_length == 120 for f in fields)
    assert any(cs.values == ["ACTIVE", "CLOSED"] for cs in codesets)
    assert any(e.edge_type == "FOREIGN_KEY" for e in lineage)


def test_mysql_rw_user_refused_unless_named_override(mysql_fixture: dict[str, str | int]) -> None:
    sys_cfg = SystemConfig(
        system_id="mysql_erp_rw",
        logical_system="erp",
        environment=EnvironmentClass.PRODUCTION,
        dialect="mysql",
        host=str(mysql_fixture["host"]),
        port=int(mysql_fixture["port"]),
        database=str(mysql_fixture["database"]),
        username="g1c_rw",
        in_scope_schemas=["g1c_mysql_erp"],
    )
    pack = MySQLDialectPack()
    ro = pack.test_connection_and_read_only(sys_cfg, password="rw_test_pw")
    assert ro.passed is False
    with pytest.raises(PermissionError):
        list(pack.extract_chunks(sys_cfg, password="rw_test_pw"))

    override_cfg = sys_cfg.model_copy(
        update={
            "read_only_override": ReadOnlyOverride(
                approved_by="Jordan Lee", reason="Approved MySQL read-only scan"
            )
        }
    )
    batches = list(pack.extract_chunks(override_cfg, password="rw_test_pw"))
    assert sum(len(b.datasets) for b in batches) == 2
