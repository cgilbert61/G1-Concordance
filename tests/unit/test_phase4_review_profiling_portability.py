"""Unit tests for Phase 4: profiling sketches, decisions/packets/collisions, portability, retraining, Review Console."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from g1_concordance import (
    Concordance,
    DecisionVerdict,
    EnvironmentClass,
    EstateConfig,
    SystemConfig,
    materialize_sample_estate,
)
from g1_concordance.console import create_app
from g1_concordance.profiling import compute_minhash_from_values, jaccard_from_minhash
from g1_concordance.project_bundle import export_project_bundle, import_project_bundle


def test_profiling_sketches_overlap_without_moving_records(tmp_path: Path) -> None:
    mh_a = compute_minhash_from_values(["a@x.com", "b@x.com", "c@x.com", "d@x.com"])
    mh_b = compute_minhash_from_values(["a@x.com", "b@x.com", "c@x.com", "e@x.com"])
    mh_c = compute_minhash_from_values(["zzz", "yyy", "xxx"])
    assert jaccard_from_minhash(mh_a, mh_b) > 0.4
    assert jaccard_from_minhash(mh_a, mh_c) < 0.2

    # End-to-end scan with per-system enable_profiling=True
    cat1 = tmp_path / "c1.json"
    cat1.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "schema": "core",
                        "name": "customers",
                        "columns": [
                            {
                                "name": "cust_email",
                                "type": "varchar(120)",
                                "sample_values": ["u1@acme.test", "u2@acme.test", "u3@acme.test"],
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    client = Concordance(tmp_path / "data")
    proj = client.open_project("prof_proj")
    try:
        cfg = EstateConfig(
            project_name="Profiling Test",
            environment_class=EnvironmentClass.PRODUCTION,
            systems=[
                SystemConfig(
                    system_id="sys_prof",
                    logical_system="erp",
                    dialect="synthetic",
                    in_scope_schemas=["core"],
                    synthetic_catalog_path=str(cat1),
                    enable_profiling=True,
                )
            ],
        )
        proj.save_config(cfg, actor="Data Steward")
        res = proj.run_scan(no_ai=True)
        assert "sys_prof" in res.coverage.statement.profiled_systems
        sketches = proj.store.get_profile_sketches(res.run_id)
        assert len(sketches) == 1
        assert sketches[0].distinct_count == 3
        assert len(sketches[0].minhash) == 32
        # Raw sample values must NEVER appear in the stored sketch JSON
        assert "u1@acme.test" not in sketches[0].model_dump_json()
    finally:
        proj.close()


def test_decisions_packets_collisions_portability_and_retraining(tmp_path: Path) -> None:
    client1 = Concordance(tmp_path / "install_1")
    proj = client1.open_project("estate_a")
    try:
        cfg = materialize_sample_estate(tmp_path / "cats")
        proj.save_config(cfg, actor="Alex Rivera")
        # Store a secret in local store to verify export NEVER leaks it
        proj.secrets.initialize("StrongPassphrase123!")
        proj.secrets.set_secret("erp_db_pass", "TOP_SECRET_NEVER_EXPORTED")

        res = proj.run_scan(no_ai=True)
        conflicts = res.conflicts
        assert len(conflicts) >= 2

        # Anonymous decision MUST be rejected
        with pytest.raises(ValueError, match="named person"):
            proj.decisions.record_conflict_decision(
                conflicts[0], verdict=DecisionVerdict.SAME_CONCEPT, decider_name="   "
            )

        # Bulk decisions: 1 attributed record per conflict pair
        recs = proj.decisions.record_bulk_decisions(
            conflicts[:2],
            verdict=DecisionVerdict.SAME_CONCEPT,
            decider_name="Alex Rivera",
            rationale="Confirmed unified business attribute",
        )
        assert len(recs) >= 2

        # Export per-owner packets and simulate an opposite-verdict packet collision
        pkt_dir = tmp_path / "packets"
        written = proj.decisions.export_owner_packets(res.run_id, pkt_dir)
        assert len(written) >= 1
        sample_pkt = json.loads(next(iter(written.values())).read_text(encoding="utf-8"))
        # Build two colliding packets on conflicts[2] (or conflicts[0])
        target_item = sample_pkt["items"][0]
        pkt_a = {
            **sample_pkt,
            "packet_id": "pkt_a",
            "items": [{**target_item, "verdict": "SAME_CONCEPT", "decider_name": "Owner A", "rationale": "Same"}],
        }
        pkt_b = {
            **sample_pkt,
            "packet_id": "pkt_b",
            "items": [{**target_item, "verdict": "DIFFERENT_CONCEPT", "decider_name": "Owner B", "rationale": "Different"}],
        }
        imp_res = proj.decisions.import_completed_packets(
            res.run_id, [pkt_a, pkt_b], importer_actor="Governance Lead"
        )
        assert len(imp_res.collisions_detected) >= 1
        assert imp_res.collisions_detected[0].conflict_type == "DECISION_COLLISION"

        # Deliberate, logged per-estate scorer retraining
        retrain_rep = proj.retrain_scorer(actor="Alex Rivera")
        assert retrain_rep.version == 1
        assert retrain_rep.sample_count >= 1
        assert 0.0 <= retrain_rep.training_precision <= 1.0
        assert 0.0 <= retrain_rep.training_recall <= 1.0
        assert any(e.action == "scorer_retrained" for e in proj.graph.list_activity())

        # Portable project export (NEVER credentials or private keys)
        bundle_path = tmp_path / "estate_a.g1c.json"
        export_project_bundle(proj, bundle_path, actor="Alex Rivera")
        bundle_text = bundle_path.read_text(encoding="utf-8")
        assert "TOP_SECRET_NEVER_EXPORTED" not in bundle_text
        assert "BEGIN PRIVATE KEY" not in bundle_text
    finally:
        proj.close()

    # Import into a fresh install intact
    client2 = Concordance(tmp_path / "install_2")
    imported = import_project_bundle(client2, bundle_path, actor="New Admin")
    try:
        assert len(imported.graph.list_decisions()) >= 2
        assert len(imported.graph.list_runs()) == 1
        assert imported.store.get_latest_scorer_weights(imported.project_id) is not None
    finally:
        imported.close()


def test_phase4_review_console_api_end_to_end(tmp_path: Path) -> None:
    app = create_app(tmp_path / "review_console")
    with TestClient(app) as tc:
        tc.post("/api/auth/setup", json={"access_secret": "ReviewConsoleSecret1!", "actor": "Morgan"})
        tc.post(
            "/api/projects",
            json={
                "project_id": "rev",
                "project_name": "Review Estate",
                "environment_class": "production",
                "actor": "Morgan",
            },
        )
        tc.post("/api/projects/rev/sample-estate?actor=Morgan")
        rid = tc.post("/api/projects/rev/runs", json={"no_ai": True, "actor": "Morgan"}).json()["run_id"]
        for _ in range(100):
            if tc.get(f"/api/projects/rev/runs/{rid}").json()["run"]["status"] == "completed":
                break
            time.sleep(0.1)

        # Concepts + Graph
        concepts_resp = tc.get(f"/api/projects/rev/runs/{rid}/concepts").json()
        assert len(concepts_resp["concepts"]) >= 4

        # Conflicts + Bulk Decision (rejects blank decider)
        cfls = tc.get(f"/api/projects/rev/runs/{rid}/conflicts").json()["conflicts"]
        assert len(cfls) >= 2
        assert (
            tc.post(
                f"/api/projects/rev/runs/{rid}/decisions",
                json={"conflict_ids": [cfls[0]["conflict_id"]], "verdict": "SAME_CONCEPT", "decider_name": "   "},
            ).status_code
            == 400
        )
        dec_ok = tc.post(
            f"/api/projects/rev/runs/{rid}/decisions",
            json={
                "conflict_ids": [cfls[0]["conflict_id"], cfls[1]["conflict_id"]],
                "verdict": "SAME_CONCEPT",
                "decider_name": "Morgan Chen",
                "rationale": "Bulk approved",
            },
        )
        assert dec_ok.status_code == 200
        assert dec_ok.json()["recorded"] >= 2

        # Estate-wide search
        s_resp = tc.get("/api/projects/rev/search?q=email").json()
        assert len(s_resp["hits"]) >= 2

        # Retrain & Export Bundle
        rt = tc.post("/api/projects/rev/retrain", json={"actor": "Morgan Chen"})
        assert rt.status_code == 200
        assert rt.json()["version"] == 1

        bundle = tc.get("/api/projects/rev/export-bundle?actor=Morgan+Chen").json()
        assert bundle["bundle_type"] == "g1_concordance_project"
        imp = tc.post(
            "/api/projects/import-bundle",
            json={"bundle": bundle, "target_project_id": "rev_copy", "actor": "Morgan Chen"},
        )
        assert imp.status_code == 200
        assert imp.json()["project_id"] == "rev_copy"
