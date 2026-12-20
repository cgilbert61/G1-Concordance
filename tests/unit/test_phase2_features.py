"""Unit tests for Phase 2: behavior layer, AI jobs 2 & 3, CLI search, incremental rescan, cloud/network discovery, dialects."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from g1_concordance import Concordance, materialize_sample_estate
from g1_concordance.ai import AIController, GeminiProviderAdapter
from g1_concordance.behavior import extract_joins_from_sql, parse_query_history_file
from g1_concordance.cli import app as cli_app
from g1_concordance.discovery import (
    discover_aws_rds,
    discover_azure_sql,
    discover_gcp_cloudsql,
    fingerprint_declared_ranges,
)
from g1_concordance.models import AIConfig, EnvironmentClass
from g1_concordance.plugins import list_dialects
from g1_concordance.storage import DuckDBGraphStore


def test_behavior_layer_parses_joins_and_retention_window(tmp_path: Path) -> None:
    sql = """
    SELECT c.id, o.order_total
    FROM core.customers c
    JOIN core.orders o ON o.customer_id = c.id
    """
    joins = extract_joins_from_sql(sql, system_id="erp_prod", default_schema="core")
    assert len(joins) == 1
    assert joins[0][1] == "customer_id" or joins[0][3] == "customer_id"

    qh_path = tmp_path / "query_history.json"
    qh_path.write_text(
        json.dumps(
            {
                "window_start": "2026-11-19T00:00:00Z",
                "window_end": "2026-12-19T00:00:00Z",
                "queries": [{"sql": sql, "calls": 250, "is_report": True}],
            }
        ),
        encoding="utf-8",
    )
    edges, window = parse_query_history_file(qh_path, system_id="erp_prod", default_schema="core")
    assert len(edges) == 1
    assert edges[0].edge_type == "OBSERVED_JOIN"
    assert edges[0].weight == 500.0  # 250 calls * 2.0 report weight
    assert window.retention_days == 30.0
    assert window.query_count == 1


def test_ai_jobs_2_and_3_embeddings_and_stored_procedures() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "batchEmbedContents" in str(request.url):
            return httpx.Response(
                200,
                json={"embeddings": [{"values": [0.9, 0.1]}, {"values": [0.88, 0.12]}]},
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        [
                                            {
                                                "source_table": "core.orders",
                                                "target_table": "core.customers",
                                                "join_columns": ["customer_id=id"],
                                                "edge_type": "STORED_PROC_JOIN",
                                            }
                                        ]
                                    )
                                }
                            ]
                        }
                    }
                ],
                "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 20},
            },
        )

    adapter = GeminiProviderAdapter(
        model="gemini-2.5-flash",
        api_key="EXAMPLE_PLACEHOLDER_MOCK_KEY",
        transport=httpx.MockTransport(handler),
    )
    store = DuckDBGraphStore(":memory:")
    try:
        ctrl = AIController(
            store,
            AIConfig(
                enabled=True,
                provider="gemini",
                max_cost_usd=1.0,
                terms_acknowledged=True,
                terms_acknowledged_by="Alex Rivera",
                terms_acknowledged_at="2026-12-19T00:00:00+00:00",
                terms_acknowledged_provider="gemini",
            ),
            adapter=adapter,
        )
        vecs = ctrl.compute_embeddings("run_p2", ["cust_email", "customer_email", "cust_email"])
        assert len(vecs) == 2
        assert ctrl.calls_made == 1
        # Cached on second call
        vecs2 = ctrl.compute_embeddings("run_p2", ["customer_email", "cust_email"])
        assert vecs2 == vecs
        assert ctrl.cache_hits == 1

        sp_edges = ctrl.analyze_stored_procedure(
            "run_p2",
            "CREATE PROCEDURE p() AS BEGIN SELECT * FROM core.orders o JOIN core.customers c ON o.customer_id=c.id; END;",
        )
        assert len(sp_edges) == 1
        assert sp_edges[0]["edge_type"] == "STORED_PROC_JOIN"
        assert len(store.list_ai_audit("run_p2")) == 3
    finally:
        store.close()


def test_incremental_rescan_and_cli_estate_search(tmp_path: Path) -> None:
    client = Concordance(tmp_path / "data")
    proj = client.open_project("inc_demo")
    try:
        cfg = materialize_sample_estate(tmp_path / "cats")
        qh = tmp_path / "erp_qh.json"
        qh.write_text(
            json.dumps(
                {
                    "window_start": "2026-12-01T00:00:00Z",
                    "window_end": "2026-12-19T00:00:00Z",
                    "queries": [
                        {
                            "sql": "SELECT * FROM core.orders o JOIN core.customers c ON o.customer_id = c.id",
                            "calls": 100,
                            "is_report": True,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        cfg.systems[0].query_history_path = str(qh)
        proj.save_config(cfg, actor="Ops")

        r1 = proj.run_scan(no_ai=True)
        assert len(r1.coverage.statement.behavior_windows) == 1
        assert r1.coverage.statement.behavior_windows[0].retention_days == 18.0

        # Incremental rescan reuses unchanged system catalogs
        r2 = proj.run_scan(no_ai=True, incremental=True)
        reused = [
            s for s in r2.coverage.statement.systems if s.error and "Incremental reuse" in s.error
        ]
        assert len(reused) == 3

        # Estate-wide search via SDK & CLI
        sdk_hits = proj.graph.search("email")
        assert len(sdk_hits) >= 2
    finally:
        proj.close()

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        ["search", "email", "--project", "inc_demo", "--data-dir", str(tmp_path / "data"), "--json"],
    )
    assert res.exit_code == 0
    assert "cust_email" in res.stdout


def test_cloud_discovery_and_declared_range_fingerprinting() -> None:
    class FakeRDS:
        def describe_db_instances(self) -> dict[str, object]:
            return {
                "DBInstances": [
                    {
                        "DBInstanceIdentifier": "erp-prod-01",
                        "Engine": "aurora-postgresql",
                        "DBName": "erp",
                        "Endpoint": {"Address": "erp.rds.internal", "Port": 5432},
                        "TagList": [{"Key": "logical_system", "Value": "erp"}],
                    }
                ]
            }

    aws_sys = discover_aws_rds("us-east-1", account_id="123456789012", rds_client=FakeRDS())
    assert len(aws_sys) == 1 and aws_sys[0].dialect == "postgres"

    gcp_sys = discover_gcp_cloudsql(
        "my-gcp-proj",
        instances=[
            {
                "name": "crm-sql",
                "databaseVersion": "MYSQL_8_0",
                "ipAddresses": [{"ipAddress": "10.0.0.5"}],
            }
        ],
    )
    assert len(gcp_sys) == 1 and gcp_sys[0].dialect == "mysql"

    az_sys = discover_azure_sql(
        "sub-1",
        "rg-data",
        environment=EnvironmentClass.PRODUCTION,
        servers=[{"name": "fin-sql", "fully_qualified_domain_name": "fin-sql.database.windows.net"}],
    )
    assert len(az_sys) == 1 and az_sys[0].dialect == "mssql"

    # Network fingerprinting: inside declared CIDR succeeds, outside CIDR is REFUSED
    eps = fingerprint_declared_ranges(
        ["10.20.0.0/24"],
        target_hosts=["10.20.0.10"],
        probe_fn=lambda h, p, _t: p == 5432,
    )
    assert len(eps) == 1 and eps[0].suspected_dialect == "postgres"

    with pytest.raises(ValueError, match="outside declared network ranges"):
        fingerprint_declared_ranges(["10.20.0.0/24"], target_hosts=["192.168.1.1"])


def test_all_phase2_dialects_registered() -> None:
    dialects = set(list_dialects())
    assert {"postgres", "mysql", "mssql", "oracle", "snowflake", "bigquery", "databricks", "synthetic"} <= dialects
