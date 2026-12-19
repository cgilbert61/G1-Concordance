"""Unit tests for Phase 3: SaaS describe connectors, Purview/Collibra, DataHub/OpenMetadata."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from g1_concordance import Concordance, EnvironmentClass, EstateConfig, SystemConfig
from g1_concordance.extraction.catalogs import CollibraCatalogPack, PurviewCatalogPack
from g1_concordance.extraction.saas import (
    NetSuiteConnector,
    SalesforceConnector,
    SAPConnector,
    ServiceNowConnector,
    WorkdayConnector,
)
from g1_concordance.plugins import list_dialects


def test_salesforce_and_servicenow_describe_connectors() -> None:
    def sf_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/sobjects/"):
            return httpx.Response(200, json={"sobjects": [{"name": "Account"}]})
        return httpx.Response(
            200,
            json={
                "label": "Account",
                "fields": [
                    {"name": "Id", "type": "id", "nillable": False},
                    {"name": "Email__c", "type": "email", "length": 120, "nillable": True},
                    {
                        "name": "Status__c",
                        "type": "picklist",
                        "picklistValues": [{"value": "ACTIVE"}, {"value": "CLOSED"}],
                    },
                    {"name": "ParentId", "type": "reference", "referenceTo": ["Account"]},
                ],
            },
        )

    sf_sys = SystemConfig(
        system_id="sf_prod",
        logical_system="crm",
        dialect="salesforce",
        host="acme.my.salesforce.com",
    )
    sf = SalesforceConnector(transport=httpx.MockTransport(sf_handler))
    assert sf.test_connection_and_read_only(sf_sys, password="EXAMPLE_PLACEHOLDER_TOKEN").passed
    batch = sf.describe_objects(sf_sys, token="EXAMPLE_PLACEHOLDER_TOKEN")
    assert len(batch.datasets) == 1
    assert len(batch.fields) == 4
    assert len(batch.codesets) == 1
    assert len(batch.lineage_edges) == 1

    def sn_handler(req: httpx.Request) -> httpx.Response:
        if "sys_db_object" in req.url.path:
            return httpx.Response(200, json={"result": [{"name": "incident", "label": "Incident"}]})
        return httpx.Response(
            200,
            json={
                "result": [
                    {"name": "incident", "element": "sys_id", "internal_type": "string", "mandatory": True},
                    {"name": "incident", "element": "caller_id", "internal_type": "reference", "reference": "sys_user"},
                ]
            },
        )

    sn_sys = SystemConfig(
        system_id="sn_prod",
        logical_system="itsm",
        dialect="servicenow",
        host="acme.service-now.com",
    )
    sn = ServiceNowConnector(transport=httpx.MockTransport(sn_handler))
    sn_batch = sn.describe_objects(sn_sys, token="EXAMPLE_PLACEHOLDER_TOKEN")
    assert len(sn_batch.datasets) == 1
    assert len(sn_batch.fields) == 2
    assert len(sn_batch.lineage_edges) == 1


def test_sap_sql_and_rfc_modes() -> None:
    # SQL mode (DD02L / DD03L)
    def fake_sql(sql: str, params: tuple[object, ...]) -> list[tuple[object, ...]]:
        if "DD02L" in sql:
            return [("KNA1", "TRANSP")]
        return [("KNA1", "KUNNR", 1, "CHAR", 10, 0, "X", ""), ("KNA1", "LAND1", 2, "CHAR", 3, 0, "", "T005")]

    sap_sql_sys = SystemConfig(
        system_id="sap_sql",
        logical_system="sap_erp",
        dialect="sap",
        saas_config={"access_mode": "sql", "tables": ["KNA1"]},
    )
    b_sql = SAPConnector(sql_executor=fake_sql).describe_objects(sap_sql_sys)
    assert len(b_sql.datasets) == 1
    assert len(b_sql.fields) == 2
    assert len(b_sql.lineage_edges) == 1

    # RFC mode (DDIF_FIELDINFO_GET)
    def fake_rfc(fn: str, params: dict[str, object]) -> dict[str, object]:
        assert fn == "DDIF_FIELDINFO_GET"
        return {
            "DFIES_TAB": [
                {"FIELDNAME": "KUNNR", "POSITION": 1, "DATATYPE": "CHAR", "LENG": 10, "KEYFLAG": "X"},
                {"FIELDNAME": "NAME1", "POSITION": 2, "DATATYPE": "CHAR", "LENG": 35, "KEYFLAG": ""},
            ]
        }

    sap_rfc_sys = SystemConfig(
        system_id="sap_rfc",
        logical_system="sap_erp",
        dialect="sap",
        saas_config={"access_mode": "rfc", "tables": ["KNA1"]},
    )
    b_rfc = SAPConnector(rfc_caller=fake_rfc).describe_objects(sap_rfc_sys)
    assert len(b_rfc.datasets) == 1
    assert len(b_rfc.fields) == 2


def test_workday_netsuite_purview_and_collibra() -> None:
    wd = WorkdayConnector(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={"objects": [{"name": "Worker", "fields": [{"name": "worker_id", "type": "string", "required": True}]}]},
            )
        )
    )
    wd_batch = wd.describe_objects(
        SystemConfig(system_id="wd_prod", logical_system="hr", dialect="workday", host="wd.example.com")
    )
    assert len(wd_batch.datasets) == 1 and len(wd_batch.fields) == 1

    def ns_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/metadata-catalog/"):
            return httpx.Response(200, json={"items": [{"name": "customer"}]})
        return httpx.Response(
            200,
            json={
                "title": "Customer",
                "required": ["email"],
                "properties": {"email": {"type": "string", "maxLength": 255}},
            },
        )

    ns = NetSuiteConnector(transport=httpx.MockTransport(ns_handler))
    ns_batch = ns.describe_objects(
        SystemConfig(system_id="ns_prod", logical_system="fin", dialect="netsuite", host="ns.example.com")
    )
    assert len(ns_batch.datasets) == 1 and len(ns_batch.fields) == 1

    pv = PurviewCatalogPack(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "entities": [
                        {
                            "guid": "g1",
                            "attributes": {"name": "customers", "qualifiedName": "db.core.customers"},
                            "columns": [{"name": "cust_email", "dataType": "varchar"}],
                        },
                        {
                            "guid": "g2",
                            "attributes": {"name": "orders", "qualifiedName": "db.core.orders"},
                            "columns": [{"name": "order_id", "dataType": "bigint"}],
                        },
                    ],
                    "lineage": [{"fromEntityId": "g2", "toEntityId": "g1"}],
                },
            )
        )
    )
    pv_batches = list(
        pv.extract_chunks(
            SystemConfig(system_id="pv_prod", logical_system="catalog", dialect="purview", host="pv.example.com")
        )
    )
    assert len(pv_batches[0].datasets) == 2 and len(pv_batches[0].lineage_edges) == 1

    col = CollibraCatalogPack(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "name": "customers",
                            "type": {"name": "Table"},
                            "domain": {"name": "finance"},
                            "columns": [{"name": "email", "dataType": "varchar"}],
                        }
                    ]
                },
            )
        )
    )
    col_batches = list(
        col.extract_chunks(
            SystemConfig(system_id="col_prod", logical_system="catalog", dialect="collibra", host="col.example.com")
        )
    )
    assert len(col_batches[0].datasets) == 1 and len(col_batches[0].fields) == 1


def test_datahub_and_openmetadata_end_to_end_reconciliation(tmp_path: Path) -> None:
    dh_file = tmp_path / "datahub.json"
    dh_file.write_text(
        json.dumps(
            [
                {
                    "urn": "urn:li:dataset:(urn:li:dataPlatform:postgres,core.customers,PROD)",
                    "aspects": {
                        "datasetProperties": {"description": "ERP customers"},
                        "schemaMetadata": {
                            "primaryKeys": ["customer_id"],
                            "fields": [
                                {"fieldPath": "customer_id", "nativeDataType": "bigint", "nullable": False},
                                {"fieldPath": "cust_email", "nativeDataType": "varchar(120)", "nullable": False},
                            ],
                        },
                    },
                }
            ]
        ),
        encoding="utf-8",
    )

    om_file = tmp_path / "openmetadata.json"
    om_file.write_text(
        json.dumps(
            {
                "data": [
                    {
                        "name": "customer",
                        "fullyQualifiedName": "crm.sales.customer",
                        "databaseSchema": {"name": "sales"},
                        "columns": [
                            {"name": "customer_id", "dataType": "UUID", "constraint": "PRIMARY_KEY"},
                            {"name": "customer_email", "dataType": "VARCHAR", "dataLength": 255},
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    client = Concordance(tmp_path / "data")
    proj = client.open_project("p3_ingest")
    try:
        cfg = EstateConfig(
            project_name="Catalog Ingest Estate",
            environment_class=EnvironmentClass.PRODUCTION,
            systems=[
                SystemConfig(
                    system_id="dh_erp",
                    logical_system="erp",
                    dialect="datahub",
                    catalog_ingest_path=str(dh_file),
                ),
                SystemConfig(
                    system_id="om_crm",
                    logical_system="crm",
                    dialect="openmetadata",
                    catalog_ingest_path=str(om_file),
                ),
            ],
        )
        proj.save_config(cfg, actor="Platform Architect")
        res = proj.run_scan(no_ai=True)
        assert res.status.value == "completed"
        assert len(res.concepts) >= 2
        assert any(c.conflict_type == "TYPE_MISMATCH" for c in res.conflicts)
    finally:
        proj.close()

    dialects = set(list_dialects())
    assert {
        "salesforce",
        "servicenow",
        "sap",
        "workday",
        "netsuite",
        "purview",
        "collibra",
        "datahub",
        "openmetadata",
    } <= dialects
