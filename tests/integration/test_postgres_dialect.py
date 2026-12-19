"""Live containerized PostgreSQL dialect pack & catalog-only read-only enforcement tests.

Per Work Order §7: Each dialect query pack is tested in CI against a containerized
fixture database of its own dialect — a pack tested against a mock catalog is a rumor.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

import psycopg
import pytest

from g1_concordance.extraction import PostgresDialectPack
from g1_concordance.models import EnvironmentClass, ReadOnlyOverride, SystemConfig

ADMIN_DSN = os.environ.get("G1C_TEST_PG_ADMIN_DSN")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not ADMIN_DSN, reason="G1C_TEST_PG_ADMIN_DSN not set"),
]


@pytest.fixture(scope="module")
def pg_fixture_info() -> dict[str, str | int]:
    assert ADMIN_DSN is not None
    parsed = urlparse(ADMIN_DSN)
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS g1c_erp CASCADE;")
            cur.execute("DROP SCHEMA IF EXISTS g1c_scratch CASCADE;")
            cur.execute("CREATE SCHEMA g1c_erp;")
            cur.execute("CREATE SCHEMA g1c_scratch;")

            cur.execute("CREATE TYPE g1c_erp.cust_status_enum AS ENUM ('ACTIVE', 'CLOSED');")
            cur.execute(
                """
                CREATE TABLE g1c_erp.customers (
                    customer_id BIGINT PRIMARY KEY,
                    email_addr VARCHAR(120) NOT NULL UNIQUE,
                    status g1c_erp.cust_status_enum NOT NULL
                );
                COMMENT ON COLUMN g1c_erp.customers.email_addr IS 'Contact alice@example.com for billing';
                """
            )
            cur.execute(
                """
                CREATE TABLE g1c_erp.orders (
                    order_id BIGINT PRIMARY KEY,
                    customer_id BIGINT NOT NULL REFERENCES g1c_erp.customers(customer_id),
                    total_amt NUMERIC(12, 2) NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE VIEW g1c_erp.v_customer_orders AS
                SELECT c.customer_id, o.order_id, o.total_amt
                FROM g1c_erp.customers c JOIN g1c_erp.orders o ON o.customer_id = c.customer_id;
                """
            )

            # Create strictly read-only role on g1c_erp (with benign write on out-of-scope g1c_scratch)
            cur.execute(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'g1c_ro_user') THEN
                        CREATE ROLE g1c_ro_user LOGIN PASSWORD 'ro_test_pw';
                    END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'g1c_rw_user') THEN
                        CREATE ROLE g1c_rw_user LOGIN PASSWORD 'rw_test_pw';
                    END IF;
                END$$;
                """
            )
            cur.execute("REVOKE ALL ON SCHEMA g1c_erp FROM PUBLIC, g1c_ro_user, g1c_rw_user;")
            cur.execute("GRANT USAGE ON SCHEMA g1c_erp TO g1c_ro_user;")
            cur.execute("GRANT SELECT ON ALL TABLES IN SCHEMA g1c_erp TO g1c_ro_user;")
            # Benign out-of-scope write privilege must NOT trigger refusal
            cur.execute("GRANT ALL ON SCHEMA g1c_scratch TO g1c_ro_user;")

            # Write-capable role on in-scope schema MUST trigger refusal
            cur.execute("GRANT USAGE, CREATE ON SCHEMA g1c_erp TO g1c_rw_user;")
            cur.execute("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA g1c_erp TO g1c_rw_user;")

    return {
        "host": parsed.hostname or "localhost",
        "port": parsed.port or 5432,
        "database": (parsed.path or "/postgres").lstrip("/"),
    }


def test_postgres_ro_user_passes_and_streams_catalog(pg_fixture_info: dict[str, str | int]) -> None:
    sys_cfg = SystemConfig(
        system_id="pg_erp_prod",
        logical_system="erp",
        environment=EnvironmentClass.PRODUCTION,
        dialect="postgres",
        host=str(pg_fixture_info["host"]),
        port=int(pg_fixture_info["port"]),
        database=str(pg_fixture_info["database"]),
        username="g1c_ro_user",
        in_scope_schemas=["g1c_erp"],
        chunk_size=10,
    )
    pack = PostgresDialectPack()
    ro = pack.test_connection_and_read_only(sys_cfg, password="ro_test_pw")
    assert ro.passed is True, ro.message

    batches = list(pack.extract_chunks(sys_cfg, password="ro_test_pw"))
    datasets = [d for b in batches for d in b.datasets]
    fields = [f for b in batches for f in b.fields]
    codesets = [cs for b in batches for cs in b.codesets]
    lineage = [e for b in batches for e in b.lineage_edges]

    table_names = {d.table_name for d in datasets}
    assert {"customers", "orders", "v_customer_orders"} <= table_names
    assert any(f.column_name == "email_addr" and f.max_length == 120 for f in fields)
    assert any(cs.values == ["ACTIVE", "CLOSED"] for cs in codesets)
    assert any(e.edge_type == "FOREIGN_KEY" for e in lineage)
    assert any(e.edge_type == "VIEW_DEPENDENCY" for e in lineage)


def test_postgres_rw_user_refused_unless_named_override(pg_fixture_info: dict[str, str | int]) -> None:
    sys_cfg = SystemConfig(
        system_id="pg_erp_rw",
        logical_system="erp",
        environment=EnvironmentClass.PRODUCTION,
        dialect="postgres",
        host=str(pg_fixture_info["host"]),
        port=int(pg_fixture_info["port"]),
        database=str(pg_fixture_info["database"]),
        username="g1c_rw_user",
        in_scope_schemas=["g1c_erp"],
    )
    pack = PostgresDialectPack()
    ro = pack.test_connection_and_read_only(sys_cfg, password="rw_test_pw")
    assert ro.passed is False
    assert len(ro.write_privileges) >= 1

    with pytest.raises(PermissionError):
        list(pack.extract_chunks(sys_cfg, password="rw_test_pw"))

    # With named human override, extraction succeeds (still in read-only transaction mode)
    sys_override = sys_cfg.model_copy(
        update={
            "read_only_override": ReadOnlyOverride(
                approved_by="Morgan Chen", reason="Temporary read-only scan approval"
            )
        }
    )
    batches = list(pack.extract_chunks(sys_override, password="rw_test_pw"))
    assert sum(len(b.datasets) for b in batches) >= 3
