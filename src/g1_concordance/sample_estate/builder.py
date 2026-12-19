"""Bundled sample estate so a new user gets a complete first run in minutes."""

from __future__ import annotations

import json
from pathlib import Path

from g1_concordance.models import EnvironmentClass, EstateConfig, SystemConfig

_ERP_CATALOG = {
    "tables": [
        {
            "schema": "core",
            "name": "customers",
            "owner": "ERP Data Team",
            "comment": "Master customer table. Contact erp-ops@example.com for schema changes.",
            "columns": [
                {"name": "id", "type": "bigint", "is_primary_key": True, "nullable": False},
                {"name": "created_at", "type": "timestamptz", "nullable": False},
                {"name": "updated_at", "type": "timestamptz", "nullable": False},
                {"name": "cust_code", "type": "varchar(20)", "max_length": 20, "is_unique": True, "nullable": False},
                {"name": "cust_email", "type": "varchar(120)", "max_length": 120, "nullable": False},
                {"name": "cust_status", "type": "enum", "enum_values": ["ACTIVE", "INACTIVE", "CLOSED"], "nullable": False},
                {"name": "credit_limit", "type": "numeric(12,2)", "numeric_precision": 12, "numeric_scale": 2, "nullable": True},
            ],
        },
        {
            "schema": "core",
            "name": "orders",
            "owner": "ERP Data Team",
            "columns": [
                {"name": "id", "type": "bigint", "is_primary_key": True, "nullable": False},
                {"name": "created_at", "type": "timestamptz", "nullable": False},
                {"name": "customer_id", "type": "bigint", "is_foreign_key": True, "nullable": False},
                {"name": "order_total", "type": "numeric(12,2)", "numeric_precision": 12, "numeric_scale": 2, "nullable": False},
                {"name": "curr_cd", "type": "char(3)", "max_length": 3, "nullable": False},
            ],
            "foreign_keys": [
                {"name": "fk_orders_customer", "columns": ["customer_id"], "ref_schema": "core", "ref_table": "customers", "ref_columns": ["id"]}
            ],
        },
        {
            "schema": "core",
            "name": "invoices",
            "owner": "Finance Engineering",
            "columns": [
                {"name": "id", "type": "bigint", "is_primary_key": True, "nullable": False},
                {"name": "created_at", "type": "timestamptz", "nullable": False},
                {"name": "customer_id", "type": "bigint", "is_foreign_key": True, "nullable": False},
                {"name": "inv_amt", "type": "numeric(12,2)", "numeric_precision": 12, "numeric_scale": 2, "nullable": False},
                {"name": "curr_cd", "type": "char(3)", "max_length": 3, "nullable": False},
            ],
            "foreign_keys": [
                {"name": "fk_invoices_customer", "columns": ["customer_id"], "ref_schema": "core", "ref_table": "customers", "ref_columns": ["id"]}
            ],
        },
    ]
}

_CRM_CATALOG = {
    "tables": [
        {
            "schema": "sales",
            "name": "customer_accounts",
            "owner": "RevOps",
            "comment": "CRM customer accounts. Example SSN 123-45-6789 must be redacted by sanitizer.",
            "columns": [
                {"name": "id", "type": "uuid", "is_primary_key": True, "nullable": False},
                {"name": "created_at", "type": "timestamptz", "nullable": False},
                {"name": "updated_at", "type": "timestamptz", "nullable": False},
                {"name": "customer_code", "type": "varchar(36)", "max_length": 36, "is_unique": False, "nullable": True},
                {"name": "customer_email", "type": "varchar(255)", "max_length": 255, "nullable": True},
                {"name": "customer_status", "type": "enum", "enum_values": ["ACTIVE", "PROSPECT", "SUSPENDED", "CLOSED"], "nullable": False},
                {"name": "credit_limit", "type": "numeric(18,4)", "numeric_precision": 18, "numeric_scale": 4, "nullable": False},
            ],
        },
        {
            "schema": "sales",
            "name": "sales_orders",
            "owner": "RevOps",
            "columns": [
                {"name": "id", "type": "uuid", "is_primary_key": True, "nullable": False},
                {"name": "created_at", "type": "timestamptz", "nullable": False},
                {"name": "order_total", "type": "numeric(18,4)", "numeric_precision": 18, "numeric_scale": 4, "nullable": False},
                {"name": "currency_code", "type": "varchar(10)", "max_length": 10, "nullable": False},
            ],
        },
    ]
}

_BILLING_CATALOG = {
    "tables": [
        {
            "schema": "fin",
            "name": "invoice_headers",
            "owner": "Billing Platform",
            "columns": [
                {"name": "id", "type": "bigint", "is_primary_key": True, "nullable": False},
                {"name": "created_at", "type": "timestamptz", "nullable": False},
                {"name": "invoice_amount", "type": "numeric(18,4)", "numeric_precision": 18, "numeric_scale": 4, "nullable": False},
                {"name": "currency_code", "type": "varchar(10)", "max_length": 10, "nullable": False},
            ],
        },
        {
            "schema": "fin",
            "name": "legacy_unmapped_export",
            "owner": None,
            "columns": [
                {"name": "export_batch_key", "type": "varchar(64)", "max_length": 64, "nullable": False},
                {"name": "payload_digest", "type": "varchar(128)", "max_length": 128, "nullable": True},
            ],
        },
    ]
}


def materialize_sample_estate(target_dir: Path) -> EstateConfig:
    """Write bundled sample estate catalogs into target_dir and return a ready EstateConfig."""
    target_dir.mkdir(parents=True, exist_ok=True)
    erp_path = target_dir / "erp_prod.json"
    crm_path = target_dir / "crm_prod.json"
    billing_path = target_dir / "billing_prod.json"

    erp_path.write_text(json.dumps(_ERP_CATALOG, indent=2), encoding="utf-8")
    crm_path.write_text(json.dumps(_CRM_CATALOG, indent=2), encoding="utf-8")
    billing_path.write_text(json.dumps(_BILLING_CATALOG, indent=2), encoding="utf-8")

    return EstateConfig(
        project_name="Sample Enterprise Estate",
        environment_class=EnvironmentClass.PRODUCTION,
        systems=[
            SystemConfig(
                system_id="erp_prod",
                logical_system="erp",
                environment=EnvironmentClass.PRODUCTION,
                dialect="synthetic",
                in_scope_schemas=["core"],
                owner="ERP Data Team",
                synthetic_catalog_path=str(erp_path),
            ),
            SystemConfig(
                system_id="erp_test",
                logical_system="erp",
                environment=EnvironmentClass.TEST,
                dialect="synthetic",
                in_scope_schemas=["core"],
                owner="ERP Data Team",
                synthetic_catalog_path=str(erp_path),
            ),
            SystemConfig(
                system_id="crm_prod",
                logical_system="crm",
                environment=EnvironmentClass.PRODUCTION,
                dialect="synthetic",
                in_scope_schemas=["sales"],
                owner="RevOps",
                synthetic_catalog_path=str(crm_path),
            ),
            SystemConfig(
                system_id="billing_prod",
                logical_system="billing",
                environment=EnvironmentClass.PRODUCTION,
                dialect="synthetic",
                in_scope_schemas=["fin"],
                owner="Billing Platform",
                synthetic_catalog_path=str(billing_path),
            ),
        ],
    )
