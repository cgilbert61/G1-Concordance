"""Unit tests for M3: discovery, CSV bulk import, free-text sanitization, and normalization."""

from __future__ import annotations

from pathlib import Path

from g1_concordance.config import compute_config_hash, parse_systems_csv
from g1_concordance.discovery import (
    discover_from_connection_strings,
    discover_from_dbt_profiles,
    discover_from_estate_config,
)
from g1_concordance.models import (
    CanonicalType,
    EnvironmentClass,
    EstateConfig,
    FieldRecord,
    MatchingConfig,
    SystemConfig,
    urn_dataset,
    urn_field,
)
from g1_concordance.normalization import (
    classify_fields_boilerplate,
    is_boilerplate_column,
    normalize_pg_type,
    tokenize_identifier,
)
from g1_concordance.sanitization import MetadataSanitizer


def test_discovery_separates_environment_copies() -> None:
    cfg = EstateConfig(
        project_name="Acme",
        environment_class=EnvironmentClass.PRODUCTION,
        systems=[
            SystemConfig(
                system_id="erp_prod",
                logical_system="erp",
                environment=EnvironmentClass.PRODUCTION,
            ),
            SystemConfig(
                system_id="erp_test",
                logical_system="erp",
                environment=EnvironmentClass.TEST,
            ),
            SystemConfig(
                system_id="crm_prod",
                logical_system="crm",
                environment=EnvironmentClass.PRODUCTION,
            ),
        ],
    )
    res = discover_from_estate_config(cfg)
    assert [s.system_id for s in res.in_scope_systems] == ["crm_prod", "erp_prod"]
    assert [s.system_id for s in res.out_of_env_systems] == ["erp_test"]
    assert len(res.environment_copies) == 1
    assert res.environment_copies[0].primary_system_id == "erp_prod"
    assert res.environment_copies[0].copy_system_id == "erp_test"
    assert len(compute_config_hash(cfg)) == 64


def test_discovery_dbt_profiles_and_connection_strings(tmp_path: Path) -> None:
    profiles = tmp_path / "profiles.yml"
    profiles.write_text(
        """
analytics:
  target: prod
  outputs:
    prod:
      type: postgres
      host: db.internal
      port: 5432
      dbname: warehouse
      user: ro_scanner
      schema: core
""",
        encoding="utf-8",
    )
    dbt_systems = discover_from_dbt_profiles(profiles)
    assert len(dbt_systems) == 1
    assert dbt_systems[0].system_id == "analytics_prod"
    assert dbt_systems[0].in_scope_schemas == ["core"]
    assert dbt_systems[0].secret_ref is None

    conn_systems = discover_from_connection_strings(
        [("billing_prod", "billing", "postgresql://ro_user:EXAMPLE_PLACEHOLDER_PASS@pg.local:5432/billing")]
    )
    assert len(conn_systems) == 1
    assert conn_systems[0].host == "pg.local"
    assert conn_systems[0].secret_ref is None


def test_bulk_csv_import() -> None:
    csv_data = (
        "system_id,logical_system,environment,dialect,host,port,database,username,in_scope_schemas,secret_ref,owner\n"
        "erp_prod,erp,production,postgres,erp.internal,5432,erp_db,ro_user,\"core,billing\",store:erp_pw,Data Platform\n"
        "crm_prod,crm,production,postgres,crm.internal,5432,crm_db,ro_user,public,env:CRM_PW,RevOps\n"
    )
    systems = parse_systems_csv(csv_data)
    assert len(systems) == 2
    assert systems[0].in_scope_schemas == ["core", "billing"]
    assert systems[1].secret_ref == "env:CRM_PW"


def test_sanitization_free_text_only_never_mutates_identifiers() -> None:
    sanitizer = MetadataSanitizer()
    ds_urn = urn_dataset("hr_prod", "public", "employees")
    ssn_field = FieldRecord(
        field_urn=urn_field("hr_prod", "public", "employees", "ssn"),
        dataset_urn=ds_urn,
        system_id="hr_prod",
        schema_name="public",
        table_name="employees",
        column_name="ssn",
        raw_type="varchar(11)",
        canonical_type=CanonicalType.STRING,
        comment="Example value 123-45-6789 owned by jane.doe@example.com, token=supersecret123",
    )
    pw_field = FieldRecord(
        field_urn=urn_field("hr_prod", "public", "employees", "password_hash"),
        dataset_urn=ds_urn,
        system_id="hr_prod",
        schema_name="public",
        table_name="employees",
        column_name="password_hash",
        raw_type="text",
        canonical_type=CanonicalType.STRING,
        comment="Backup via postgresql://admin:EXAMPLE_PLACEHOLDER_SECRET@host:5432/db",
    )

    clean_ssn, ev1 = sanitizer.sanitize_field(ssn_field, "run_1")
    clean_pw, ev2 = sanitizer.sanitize_field(pw_field, "run_1")

    # Structural identifiers MUST NEVER be mutated
    assert clean_ssn.column_name == "ssn"
    assert clean_pw.column_name == "password_hash"

    # Free-text comments MUST be redacted and logged
    assert "123-45-6789" not in (clean_ssn.comment or "")
    assert "jane.doe@example.com" not in (clean_ssn.comment or "")
    assert "supersecret123" not in (clean_ssn.comment or "")
    assert "EXAMPLE_PLACEHOLDER_SECRET" not in (clean_pw.comment or "")
    assert len(ev1) >= 3
    assert len(ev2) >= 1


def test_normalization_types_tokens_and_boilerplate() -> None:
    assert normalize_pg_type("character varying(120)") == CanonicalType.STRING
    assert normalize_pg_type("bigint") == CanonicalType.INTEGER
    assert normalize_pg_type("numeric(18,2)") == CanonicalType.DECIMAL
    assert normalize_pg_type("timestamp with time zone") == CanonicalType.TIMESTAMP
    assert normalize_pg_type("text[]") == CanonicalType.ARRAY
    assert normalize_pg_type("status_enum", has_enum=True) == CanonicalType.ENUM

    assert tokenize_identifier("cust_acct_nbr") == ["customer", "account", "number"]
    assert tokenize_identifier("customerAccounts") == ["customer", "account"]

    mcfg = MatchingConfig()
    assert is_boilerplate_column("created_at", mcfg) is True
    assert is_boilerplate_column("id", mcfg) is True
    assert is_boilerplate_column("customer_email", mcfg) is False

    ds_urn = urn_dataset("s1", "public", "orders")
    fields = [
        FieldRecord(
            field_urn=urn_field("s1", "public", "orders", "created_at"),
            dataset_urn=ds_urn,
            system_id="s1",
            schema_name="public",
            table_name="orders",
            column_name="created_at",
            raw_type="timestamptz",
            canonical_type=CanonicalType.TIMESTAMP,
        ),
        FieldRecord(
            field_urn=urn_field("s1", "public", "orders", "order_total"),
            dataset_urn=ds_urn,
            system_id="s1",
            schema_name="public",
            table_name="orders",
            column_name="order_total",
            raw_type="numeric(12,2)",
            canonical_type=CanonicalType.DECIMAL,
        ),
    ]
    classified = classify_fields_boilerplate(fields, mcfg)
    assert classified[0].is_boilerplate is True
    assert classified[1].is_boilerplate is False
