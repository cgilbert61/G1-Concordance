"""Unit tests for the G1 Concordance Ontology Build Pack export, §3A renderings, and verification."""

from __future__ import annotations

import json
import uuid
import zipfile
from itertools import combinations
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import g1_concordance.plugins as plugins_mod
import g1_concordance.sdk as sdk_mod
from g1_concordance import (
    ConceptTier,
    Concordance,
    DecisionVerdict,
    EnvironmentClass,
    EstateConfig,
    SystemConfig,
    compute_concept_evidence_hash,
    verify_build_pack,
)
from g1_concordance.cli import app as cli_app
from g1_concordance.console import create_app
from g1_concordance.models import ConflictRecord, DecisionRecord, canonical_pair


def _write_mixed_fixture(base: Path) -> tuple[EstateConfig, Path]:
    """Build a 2-system synthetic estate with customers, orders, invoices, FKs, and query history."""
    base.mkdir(parents=True, exist_ok=True)

    erp_catalog = {
        "tables": [
            {
                "schema": "public",
                "name": "customers",
                "owner": "finance_team",
                "comment": "Customer master table",
                "columns": [
                    {"name": "customer_id", "type": "bigint", "nullable": False, "is_primary_key": True},
                    {"name": "email_address", "type": "varchar(255)", "nullable": False},
                    {"name": "account_status", "type": "varchar(32)", "nullable": False},
                    {"name": "updated_at", "type": "timestamp", "nullable": False},
                ],
            },
            {
                "schema": "public",
                "name": "orders",
                "owner": "commerce_team",
                "comment": "Customer orders",
                "columns": [
                    {"name": "order_id", "type": "bigint", "nullable": False, "is_primary_key": True},
                    {"name": "customer_id", "type": "bigint", "nullable": False, "is_foreign_key": True},
                    {"name": "order_total_amount", "type": "numeric(12,2)", "nullable": False},
                    {"name": "updated_at", "type": "timestamp", "nullable": False},
                ],
                "foreign_keys": [
                    {
                        "name": "fk_orders_customers",
                        "columns": ["customer_id"],
                        "ref_schema": "public",
                        "ref_table": "customers",
                        "ref_columns": ["customer_id"],
                    }
                ],
            },
            {
                "schema": "public",
                "name": "invoices",
                "owner": "billing_team",
                "comment": "Billing invoices",
                "columns": [
                    {"name": "invoice_id", "type": "bigint", "nullable": False, "is_primary_key": True},
                    {"name": "customer_id", "type": "bigint", "nullable": False, "is_foreign_key": True},
                    {"name": "invoice_amount", "type": "numeric(12,2)", "nullable": False},
                ],
                "foreign_keys": [
                    {
                        "name": "fk_invoices_customers",
                        "columns": ["customer_id"],
                        "ref_schema": "public",
                        "ref_table": "customers",
                        "ref_columns": ["customer_id"],
                    }
                ],
            },
        ]
    }

    crm_catalog = {
        "tables": [
            {
                "schema": "public",
                "name": "customers",
                "owner": "crm_team",
                "comment": "CRM customer accounts",
                "columns": [
                    {"name": "customer_id", "type": "bigint", "nullable": False, "is_primary_key": True},
                    {"name": "email_address", "type": "varchar(255)", "nullable": False},
                    {"name": "account_status", "type": "integer", "nullable": False},
                    {"name": "updated_at", "type": "timestamp", "nullable": False},
                ],
            },
            {
                "schema": "public",
                "name": "orders",
                "owner": "crm_team",
                "comment": "CRM synced orders",
                "columns": [
                    {"name": "order_id", "type": "bigint", "nullable": False, "is_primary_key": True},
                    {"name": "customer_id", "type": "bigint", "nullable": False, "is_foreign_key": True},
                    {"name": "order_total_amount", "type": "numeric(12,2)", "nullable": False},
                    {"name": "updated_at", "type": "timestamp", "nullable": False},
                ],
            },
            {
                "schema": "public",
                "name": "invoices",
                "owner": "crm_team",
                "comment": "CRM billing invoices",
                "columns": [
                    {"name": "invoice_id", "type": "bigint", "nullable": False, "is_primary_key": True},
                    {"name": "customer_id", "type": "bigint", "nullable": False, "is_foreign_key": True},
                    {"name": "invoice_amount", "type": "varchar(32)", "nullable": False},
                ],
            },
        ]
    }

    erp_path = base / "erp.json"
    crm_path = base / "crm.json"
    erp_path.write_text(json.dumps(erp_catalog), encoding="utf-8")
    crm_path.write_text(json.dumps(crm_catalog), encoding="utf-8")

    cfg = EstateConfig(
        project_name="Acme Enterprise Estate",
        environment_class=EnvironmentClass.PRODUCTION,
        systems=[
            SystemConfig(
                system_id="erp_prod",
                logical_system="erp",
                environment=EnvironmentClass.PRODUCTION,
                dialect="synthetic",
                in_scope_schemas=["public"],
                synthetic_catalog_path=str(erp_path),
                enable_profiling=True,
                owner="finance_team",
            ),
            SystemConfig(
                system_id="crm_prod",
                logical_system="crm",
                environment=EnvironmentClass.PRODUCTION,
                dialect="synthetic",
                in_scope_schemas=["public"],
                synthetic_catalog_path=str(crm_path),
                enable_profiling=True,
                owner="crm_team",
            ),
        ],
    )
    return cfg, base


def _decide_concept_all_pairs(
    proj,
    run_id: str,
    concept,
    *,
    decider_name: str,
    rationale: str,
    reopened: bool = False,
) -> list[DecisionRecord]:
    """Record SAME_CONCEPT decisions for every member pair of a concept."""
    ds_map = {d.dataset_urn: d for d in proj.graph.get_datasets(run_id)}
    f_map = {f.field_urn: f for f in proj.graph.get_fields(run_id)}
    ev_hash = compute_concept_evidence_hash(concept, ds_map, f_map)
    member_urns = sorted(m.member_urn for m in concept.members)
    created: list[DecisionRecord] = []
    for u_a, u_b in combinations(member_urns, 2):
        pa, pb = canonical_pair(u_a, u_b)
        rec = DecisionRecord(
            decision_id=f"dec_{uuid.uuid4().hex[:12]}",
            urn_a=pa,
            urn_b=pb,
            verdict=DecisionVerdict.SAME_CONCEPT,
            decider_name=decider_name,
            rationale=rationale,
            evidence_hash=ev_hash,
            reopened=reopened,
        )
        proj.store.save_decision(rec)
        created.append(rec)
    return created


def test_mixed_decided_undecided_and_decision_refs(tmp_path: Path) -> None:
    """Criteria 1, 2 & 6: Decided-only partitioning, decision_ref integrity, and §3A renderings."""
    cfg, _ = _write_mixed_fixture(tmp_path / "catalogs")
    client = Concordance(tmp_path / "data")
    proj = client.create_project("acme", cfg, actor="Alex Rivera")
    try:
        scan = proj.run_scan(no_ai=True)
        concepts = proj.graph.get_concepts(scan.run_id)
        conflicts = proj.graph.get_conflicts(scan.run_id)
        ds_map = {d.dataset_urn: d for d in proj.graph.get_datasets(scan.run_id)}
        f_map = {f.field_urn: f for f in proj.graph.get_fields(scan.run_id)}

        entity_by_name = {
            c.name.lower(): c for c in concepts if c.tier == ConceptTier.ENTITY
        }
        attr_concepts = [c for c in concepts if c.tier == ConceptTier.ATTRIBUTE]

        assert "customer" in entity_by_name
        assert "order" in entity_by_name
        assert "invoice" in entity_by_name

        # Decide customer & order entities; leave invoice UNDECIDED (then colliding)
        _decide_concept_all_pairs(
            proj,
            scan.run_id,
            entity_by_name["customer"],
            decider_name="Alex Rivera",
            rationale="Confirmed shared customer entity across ERP and CRM",
        )
        _decide_concept_all_pairs(
            proj,
            scan.run_id,
            entity_by_name["order"],
            decider_name="Alex Rivera",
            rationale="Confirmed shared order entity across ERP and CRM",
        )

        # Decide customer_id, email_address, order_id, order_total_amount attributes
        # Leave account_status (has type conflict) undecided, and mark invoice_id as REOPENED
        decided_attr_targets = {"customer_id", "email_address", "order_id", "order_total_amount"}
        for attr in attr_concepts:
            col_names = {m.column_name for m in attr.members if m.column_name}
            if col_names & decided_attr_targets and not any(
                cfl.concept_urn == attr.concept_urn for cfl in conflicts
            ):
                _decide_concept_all_pairs(
                    proj,
                    scan.run_id,
                    attr,
                    decider_name="Jordan Lee",
                    rationale="Confirmed shared attribute definition",
                )
            elif "invoice_id" in col_names:
                # Record a REOPENED decision -> must stay in candidates.json
                _decide_concept_all_pairs(
                    proj,
                    scan.run_id,
                    attr,
                    decider_name="Jordan Lee",
                    rationale="Previously decided, now reopened",
                    reopened=True,
                )

        # Also inject a DECISION_COLLISION conflict on invoice to prove collisions stay candidate
        invoices_ent = entity_by_name["invoice"]
        _decide_concept_all_pairs(
            proj,
            scan.run_id,
            invoices_ent,
            decider_name="Alex Rivera",
            rationale="Initial decision before collision",
        )
        proj.store.insert_conflicts(
            scan.run_id,
            [
                ConflictRecord(
                    conflict_id="cfl_collision_invoices",
                    concept_urn=invoices_ent.concept_urn,
                    concept_name=invoices_ent.name,
                    tier=ConceptTier.ENTITY,
                    conflict_type="DECISION_COLLISION",
                    severity="critical",
                    blast_radius=10,
                    question="Two owners disagreed on invoice",
                    member_urns=[m.member_urn for m in invoices_ent.members],
                    evidence_hash=compute_concept_evidence_hash(invoices_ent, ds_map, f_map),
                )
            ],
        )

        pack_dir = tmp_path / "build_pack_dir"
        res = proj.export_build_pack(scan.run_id, pack_dir, actor="Alex Rivera", as_zip=False)

        # Verify manifest & hashes
        ver = verify_build_pack(pack_dir, trusted_fingerprint=proj.keypair.fingerprint)
        assert ver.valid is True
        assert ver.signature_valid is True

        objects_doc = json.loads((pack_dir / "objects.json").read_text(encoding="utf-8"))
        props_doc = json.loads((pack_dir / "properties.json").read_text(encoding="utf-8"))
        links_doc = json.loads((pack_dir / "links.json").read_text(encoding="utf-8"))
        cand_doc = json.loads((pack_dir / "candidates.json").read_text(encoding="utf-8"))
        dec_doc = json.loads((pack_dir / "decisions.json").read_text(encoding="utf-8"))
        manifest_doc = json.loads((pack_dir / "manifest.json").read_text(encoding="utf-8"))
        assert ver.files_verified == len(manifest_doc["manifest"]["files"])
        assert res.decided_objects == 2

        # 1. Decided objects contain ONLY customer and order; invoice (colliding) is in candidates
        obj_names = {o["api_name"] for o in objects_doc["objects"]}
        assert obj_names == {"customer", "order"}
        assert "invoice" not in obj_names

        cand_concepts = cand_doc["candidate_concepts"]
        assert all(c["status"] == "candidate" for c in cand_concepts)
        cand_names = {c["name"].lower() for c in cand_concepts}
        assert "invoice" in cand_names
        # Open conflicts attached to colliding invoice candidate
        inv_cand = next(c for c in cand_concepts if c["name"].lower() == "invoice")
        assert any(cfl["conflict_type"] == "DECISION_COLLISION" for cfl in inv_cand["open_conflicts"])

        # Reopened attribute & undecided account_status must NOT appear in properties.json
        prop_names = {p["api_name"] for p in props_doc["properties"]}
        assert "account_status" not in prop_names
        assert "status_account" not in prop_names
        assert "invoice_id" not in prop_names
        assert "identifier_invoice" not in prop_names
        assert "address_email" in prop_names
        assert "amount_order" in prop_names
        # Value shape comes from profiling sketches (aggregates only, never raw records)
        email_prop = next(p for p in props_doc["properties"] if p["api_name"] == "address_email")
        assert email_prop["value_shape"] is not None
        assert "null_rate" in email_prop["value_shape"]
        assert "distinct_count" in email_prop["value_shape"]
        assert "rows" not in email_prop["value_shape"]

        # Links: order -> customer (both decided) in links.json; invoice -> customer in candidates.json
        assert len(links_doc["links"]) >= 1
        assert any(
            lk["from_object"] == "order" and lk["to_object"] == "customer"
            for lk in links_doc["links"]
        )
        assert not any(
            lk["from_object"] == "invoice" or lk["to_object"] == "invoice"
            for lk in links_doc["links"]
        )
        assert any(
            cl["status"] == "candidate" and "invoices" in cl["source_urn"]
            for cl in cand_doc["candidate_links"]
        )

        # 2. Every decision_ref in canonical files and renderings resolves to decisions.json
        decision_ids = {d["decision_id"] for d in dec_doc["decisions"]}
        assert len(decision_ids) > 0
        for obj in objects_doc["objects"]:
            assert obj["decision_refs"]
            assert set(obj["decision_refs"]).issubset(decision_ids)
        for prop in props_doc["properties"]:
            assert prop["decision_refs"]
            assert set(prop["decision_refs"]).issubset(decision_ids)
        for lk in links_doc["links"]:
            assert lk["from_decision_refs"] and lk["to_decision_refs"]
            assert set(lk["from_decision_refs"]).issubset(decision_ids)
            assert set(lk["to_decision_refs"]).issubset(decision_ids)

        # 6. §3A Renderings
        rendering_ids = {r["renderer_id"] for r in manifest_doc["manifest"]["renderings"]}
        assert "microsoft-fabric-iq" in rendering_ids
        assert "databricks" in rendering_ids

        fab_entities = json.loads(
            (pack_dir / "renderings/microsoft-fabric-iq/entities.json").read_text(encoding="utf-8")
        )
        fab_props = json.loads(
            (pack_dir / "renderings/microsoft-fabric-iq/properties.json").read_text(encoding="utf-8")
        )
        fab_rels = json.loads(
            (pack_dir / "renderings/microsoft-fabric-iq/relationships.json").read_text(encoding="utf-8")
        )
        assert {e["entity_name"] for e in fab_entities["entities"]} == obj_names
        assert len(fab_props["properties"]) == len(props_doc["properties"])
        assert len(fab_rels["relationships"]) == len(links_doc["links"])
        for ent in fab_entities["entities"]:
            assert set(ent["decision_refs"]).issubset(decision_ids)

        dbx_uc = json.loads(
            (pack_dir / "renderings/databricks/unity_catalog_definitions.json").read_text(encoding="utf-8")
        )
        dbx_genie = json.loads(
            (pack_dir / "renderings/databricks/genie_metrics.json").read_text(encoding="utf-8")
        )
        # Honest Databricks vocabulary: table_definitions & Genie metrics, not forced object/link model
        assert "table_definitions" in dbx_uc and "objects" not in dbx_uc
        assert "metrics" in dbx_genie and "links" not in dbx_genie
        assert all(t["canonical_identifier"] in obj_names for t in dbx_uc["table_definitions"])
        for t in dbx_uc["table_definitions"]:
            assert set(t["decision_refs"]).issubset(decision_ids)
        assert len(dbx_genie["metrics"]) >= 1

        # Mapping workbook HTML is offline Light Mode (no external CDN URLs)
        wb_html = (pack_dir / "mapping_workbook.html").read_text(encoding="utf-8")
        assert "https://cdn." not in wb_html
        assert "Acme Enterprise Estate" in wb_html
        assert (pack_dir / "mapping_workbook.csv").exists()
    finally:
        proj.close()


def test_tampering_canonical_and_rendering_files_fails_verification(tmp_path: Path) -> None:
    """Criterion 3: Tampering with any canonical file, rendering file, or unlisted file fails verify_build_pack."""
    cfg, _ = _write_mixed_fixture(tmp_path / "catalogs")
    client = Concordance(tmp_path / "data")
    proj = client.create_project("acme_tamper", cfg, actor="Alex Rivera")
    try:
        scan = proj.run_scan(no_ai=True)
        pack_dir = tmp_path / "pack_dir"
        proj.export_build_pack(scan.run_id, pack_dir, actor="Alex Rivera", as_zip=False)

        assert verify_build_pack(pack_dir, trusted_fingerprint=proj.keypair.fingerprint).valid is True
        # Wrong fingerprint fails
        assert verify_build_pack(pack_dir, trusted_fingerprint="0" * 64).valid is False

        # Tamper canonical objects.json
        obj_file = pack_dir / "objects.json"
        orig_obj = obj_file.read_bytes()
        obj_file.write_bytes(orig_obj + b" ")
        res_tamper_obj = verify_build_pack(pack_dir)
        assert res_tamper_obj.valid is False
        assert "objects.json" in res_tamper_obj.mismatched_files
        obj_file.write_bytes(orig_obj)
        assert verify_build_pack(pack_dir).valid is True

        # Tamper rendering file (microsoft-fabric-iq)
        fab_file = pack_dir / "renderings/microsoft-fabric-iq/entities.json"
        orig_fab = fab_file.read_bytes()
        fab_file.write_bytes(orig_fab + b"\n")
        res_tamper_fab = verify_build_pack(pack_dir)
        assert res_tamper_fab.valid is False
        assert "renderings/microsoft-fabric-iq/entities.json" in res_tamper_fab.mismatched_files
        fab_file.write_bytes(orig_fab)

        # Tamper rendering file (databricks)
        dbx_file = pack_dir / "renderings/databricks/unity_catalog_definitions.json"
        orig_dbx = dbx_file.read_bytes()
        dbx_file.write_bytes(orig_dbx + b"\n")
        res_tamper_dbx = verify_build_pack(pack_dir)
        assert res_tamper_dbx.valid is False
        assert "renderings/databricks/unity_catalog_definitions.json" in res_tamper_dbx.mismatched_files
        dbx_file.write_bytes(orig_dbx)

        # Unlisted file fails
        rogue = pack_dir / "unlisted.txt"
        rogue.write_text("rogue", encoding="utf-8")
        res_unlisted = verify_build_pack(pack_dir)
        assert res_unlisted.valid is False
        assert "unlisted.txt" in res_unlisted.unlisted_files
        rogue.unlink()
        assert verify_build_pack(pack_dir).valid is True

        # Zip export & tamper detection
        pack_zip = tmp_path / "pack.zip"
        proj.export_build_pack(scan.run_id, pack_zip, actor="Alex Rivera", as_zip=True)
        assert verify_build_pack(pack_zip, trusted_fingerprint=proj.keypair.fingerprint).valid is True
    finally:
        proj.close()


def test_zero_decision_run_exports_cleanly(tmp_path: Path) -> None:
    """Criterion 4: Zero-decision run exports cleanly with empty settled lists and all concepts in candidates.json."""
    cfg, _ = _write_mixed_fixture(tmp_path / "catalogs")
    client = Concordance(tmp_path / "data")
    proj = client.create_project("zero_dec", cfg, actor="Alex Rivera")
    try:
        scan = proj.run_scan(no_ai=True)
        pack_dir = tmp_path / "zero_pack"
        res = proj.export_build_pack(scan.run_id, pack_dir, actor="Alex Rivera", as_zip=False)

        assert res.decided_objects == 0
        assert res.decided_properties == 0
        assert res.decided_links == 0
        assert res.candidate_concepts > 0

        assert json.loads((pack_dir / "objects.json").read_text(encoding="utf-8"))["objects"] == []
        assert json.loads((pack_dir / "properties.json").read_text(encoding="utf-8"))["properties"] == []
        assert json.loads((pack_dir / "links.json").read_text(encoding="utf-8"))["links"] == []
        assert json.loads((pack_dir / "decisions.json").read_text(encoding="utf-8"))["decisions"] == []
        assert len(json.loads((pack_dir / "candidates.json").read_text(encoding="utf-8"))["candidate_concepts"]) == res.candidate_concepts
        assert verify_build_pack(pack_dir).valid is True
    finally:
        proj.close()


def test_activity_log_and_zero_rescan_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Criterion 5: Export logs actor/timestamp/manifest_hash in Activity Log and performs zero extractor calls."""
    cfg, _ = _write_mixed_fixture(tmp_path / "catalogs")
    client = Concordance(tmp_path / "data")
    proj = client.create_project("audit_proj", cfg, actor="Alex Rivera")
    try:
        scan = proj.run_scan(no_ai=True)

        def _forbid_extractor(*_args, **_kwargs):
            raise AssertionError("Extractor/dialect must NEVER be invoked during build pack export")

        monkeypatch.setattr(plugins_mod, "get_dialect", _forbid_extractor)
        monkeypatch.setattr(sdk_mod, "get_dialect", _forbid_extractor)

        pack_zip = tmp_path / "audit_pack.zip"
        res = proj.export_build_pack(scan.run_id, pack_zip, actor="Samira Patel", as_zip=True)

        entries = proj.graph.list_activity()
        bp_events = [e for e in entries if e.action == "build_pack_exported"]
        assert len(bp_events) == 1
        ev = bp_events[0]
        assert ev.actor == "Samira Patel"
        assert ev.timestamp
        assert ev.details["run_id"] == scan.run_id
        assert ev.details["manifest_hash"] == res.manifest_sha256
    finally:
        proj.close()


def test_console_endpoint_and_cli_end_to_end(tmp_path: Path) -> None:
    """Criterion 7: Console POST /build-pack endpoint and CLI export-build-pack / verify-build-pack work end-to-end."""
    data_dir = tmp_path / "console_data"
    cfg, _ = _write_mixed_fixture(tmp_path / "catalogs")
    client = Concordance(data_dir)
    proj = client.create_project("e2e_proj", cfg, actor="Alex Rivera")
    try:
        scan = proj.run_scan(no_ai=True)
        fp = proj.keypair.fingerprint
    finally:
        proj.close()

    # 1. Console endpoint
    app = create_app(data_dir)
    tc = TestClient(app)
    r_setup = tc.post(
        "/api/auth/setup",
        json={"access_secret": "test-local-token-1234", "actor": "Alex Rivera"},
    )
    assert r_setup.status_code == 200

    r_exp = tc.post(
        f"/api/projects/e2e_proj/runs/{scan.run_id}/build-pack",
        json={"actor": "Console Operator"},
    )
    assert r_exp.status_code == 200
    assert r_exp.headers["content-type"] == "application/zip"

    downloaded_zip = tmp_path / "console_downloaded.zip"
    downloaded_zip.write_bytes(r_exp.content)
    assert zipfile.is_zipfile(downloaded_zip)
    assert verify_build_pack(downloaded_zip, trusted_fingerprint=fp).valid is True

    r_act = tc.get("/api/projects/e2e_proj/activity")
    assert r_act.status_code == 200
    assert any(
        e["action"] == "build_pack_exported" and e["actor"] == "Console Operator"
        for e in r_act.json()["entries"]
    )

    # 2. CLI export-build-pack and verify-build-pack
    runner = CliRunner()
    cli_pack = tmp_path / "cli_pack"
    res_export = runner.invoke(
        cli_app,
        [
            "export-build-pack",
            "--project",
            "e2e_proj",
            "--run-id",
            scan.run_id,
            "--output",
            str(cli_pack),
            "--actor",
            "CLI Operator",
            "--data-dir",
            str(data_dir),
        ],
    )
    assert res_export.exit_code == 0, res_export.output
    assert "Exported Ontology Build Pack" in res_export.output

    res_verify = runner.invoke(
        cli_app,
        [
            "verify-build-pack",
            str(cli_pack),
            "--trusted-fingerprint",
            fp,
        ],
    )
    assert res_verify.exit_code == 0, res_verify.output
    assert "Valid: True" in res_verify.output

    # Tamper and confirm CLI exits 1
    (cli_pack / "objects.json").write_text("tampered", encoding="utf-8")
    res_bad = runner.invoke(cli_app, ["verify-build-pack", str(cli_pack)])
    assert res_bad.exit_code == 1
