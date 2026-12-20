"""Unit tests for M7: Public SDK, CLI, bundled sample estate, and Setup Console GUI/API."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from g1_concordance import (
    Concordance,
    CoverageState,
    materialize_sample_estate,
    verify_coverage_statement,
)
from g1_concordance.cli import app as cli_app
from g1_concordance.console import create_app


def test_sdk_end_to_end_on_bundled_sample_estate(tmp_path: Path) -> None:
    client = Concordance(tmp_path / "data")
    proj = client.open_project("sample")
    try:
        cfg = materialize_sample_estate(tmp_path / "catalogs")
        proj.save_config(cfg, actor="Casey Quinn")
        res = proj.run_scan(no_ai=True)

        assert res.status.value == "completed"
        assert len(res.concepts) >= 4
        assert len(res.conflicts) >= 3
        assert any(d.table_name == "legacy_unmapped_export" for d in res.orphan_datasets)
        assert len(res.coverage.statement.environment_copies) == 1
        assert res.coverage.statement.environment_copies[0].copy_system_id == "erp_test"

        # Verify signed coverage statement standalone
        ver = verify_coverage_statement(
            res.artifacts["coverage_statement_json"],
            trusted_fingerprint=proj.keypair.fingerprint,
        )
        assert ver.valid is True
        assert res.artifacts["dossier_pdf"].read_bytes().startswith(b"%PDF-")
        assert res.artifacts["coverage_statement_pdf"].read_bytes().startswith(b"%PDF-")

        # Sanitization redacted PII in free-text comments
        san_events = proj.store.list_sanitization_events(res.run_id)
        assert len(san_events) >= 2

        # Rescan & diff
        res2 = proj.run_scan(no_ai=True)
        diff = proj.graph.diff_runs(res.run_id, res2.run_id)
        assert diff["concepts_added"] == []
        assert diff["concepts_removed"] == []
    finally:
        proj.close()


def test_cli_workflow_and_check_mode(tmp_path: Path) -> None:
    runner = CliRunner()
    data_dir = tmp_path / "cli_data"
    out_dir = tmp_path / "out"

    chk = runner.invoke(cli_app, ["--check-mode"])
    assert chk.exit_code == 0
    assert "dual-signed (Ed25519 + ML-DSA-65) over RFC8785-JCS" in chk.stdout

    init_res = runner.invoke(
        cli_app,
        ["init", "--project", "demo", "--data-dir", str(data_dir), "--sample-estate", "--actor", "Riley"],
    )
    assert init_res.exit_code == 0

    scan_res = runner.invoke(
        cli_app,
        [
            "scan",
            "--project",
            "demo",
            "--data-dir",
            str(data_dir),
            "--output-dir",
            str(out_dir),
            "--no-ai",
        ],
    )
    assert scan_res.exit_code == 0
    assert (out_dir / "coverage_statement.json").exists()
    assert (out_dir / "dossier.pdf").exists()

    ver_res = runner.invoke(cli_app, ["verify-statement", str(out_dir / "coverage_statement.json")])
    assert ver_res.exit_code == 0
    assert "Valid: True" in ver_res.stdout


def test_setup_console_auth_wizard_bulk_import_and_coverage_gate(tmp_path: Path) -> None:
    app = create_app(tmp_path / "console_data")
    with TestClient(app) as tc:
        # Unauthenticated API call MUST return 401
        assert tc.get("/api/projects").status_code == 401
        assert tc.get("/healthz").status_code == 200
        assert tc.get("/").status_code == 200

        # First-run setup
        setup_resp = tc.post(
            "/api/auth/setup",
            json={"access_secret": "LocalConsoleSecret123!", "actor": "Samira Patel"},
        )
        assert setup_resp.status_code == 200

        # Create project & load sample estate
        assert (
            tc.post(
                "/api/projects",
                json={
                    "project_id": "acme",
                    "project_name": "Acme Corp",
                    "environment_class": "production",
                    "actor": "Samira Patel",
                },
            ).status_code
            == 200
        )
        assert tc.post("/api/projects/acme/sample-estate?actor=Samira+Patel").status_code == 200

        # Bulk CSV import
        csv_body = (
            "system_id,logical_system,environment,dialect,host,port,database,username,in_scope_schemas,secret_ref,owner\n"
            "pg_extra,extra,production,postgres,127.0.0.1,5432,extra_db,ro_user,public,env:EXTRA_PW,Ops\n"
        )
        imp = tc.post("/api/projects/acme/systems/import", json={"format": "csv", "content": csv_body})
        assert imp.status_code == 200
        assert len(imp.json()["systems"]) == 1

        # Store secret write-only (must never echo plaintext value)
        sec_resp = tc.post(
            "/api/projects/acme/secrets",
            json={
                "name": "erp_db_pw",
                "value": "ultra_secret_value_never_echoed",
                "actor": "Samira Patel",
            },
        )
        assert sec_resp.status_code == 200
        assert sec_resp.json() == {"name": "erp_db_pw", "configured": True}
        assert "ultra_secret_value_never_echoed" not in sec_resp.text

        # Start background scan & wait for completion
        run_resp = tc.post(
            "/api/projects/acme/runs", json={"no_ai": True, "actor": "Samira Patel"}
        )
        assert run_resp.status_code == 200
        run_id = run_resp.json()["run_id"]

        for _ in range(60):
            r_status = tc.get(f"/api/projects/acme/runs/{run_id}").json()["run"]["status"]
            if r_status in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.1)
        assert r_status == "completed"

        # Coverage-first gate + artifact download
        cov = tc.get(f"/api/projects/acme/runs/{run_id}/coverage").json()
        assert cov["verification"]["valid"] is True
        states = {s["system_id"]: s["state"] for s in cov["coverage"]["statement"]["systems"]}
        assert states["erp_prod"] == CoverageState.SCANNED.value

        pdf_resp = tc.get(f"/api/projects/acme/runs/{run_id}/artifacts/dossier.pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.content.startswith(b"%PDF-")

        # Activity log & signing key rotation
        rot = tc.post("/api/projects/acme/keys/rotate", json={"actor": "Samira Patel"})
        assert rot.status_code == 200
        act = tc.get("/api/projects/acme/activity").json()["entries"]
        assert any(e["action"] == "signing_key_rotated" and e["actor"] == "Samira Patel" for e in act)
