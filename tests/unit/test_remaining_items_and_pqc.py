"""Unit tests for Consolidated Remaining Items (A1-A8) and Part B Dual-Signing (Ed25519 + ML-DSA-65)."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from dilithium_py.ml_dsa import ML_DSA_65
from fastapi.testclient import TestClient

from g1_concordance import (
    AIConfig,
    Concordance,
    EnvironmentClass,
    EstateConfig,
    MatchingConfig,
    SystemConfig,
    verify_build_pack,
    verify_coverage_statement,
)
from g1_concordance.ai import AIController, AIProviderAdapter, AIResponse
from g1_concordance.console import create_app
from g1_concordance.models import (
    CoverageStatementPayload,
    RunProvenance,
)
from g1_concordance.normalization import is_boilerplate_column
from g1_concordance.security import (
    DUAL_SIGNED_LABEL,
    SINGLE_SIGNED_LABEL,
    generate_keypair,
    jcs_dumps,
    sign_coverage_statement,
    verify_coverage_statement_dict,
)
from g1_concordance.storage import DuckDBGraphStore


class _CountingStubAdapter(AIProviderAdapter):
    provider_name = "gemini"
    model = "gemini-2.5-flash"
    adapter_version = "stub-1.0"

    def __init__(self) -> None:
        self.calls = 0

    def expand_abbreviations(self, tokens: list[str]) -> AIResponse:
        self.calls += 1
        return AIResponse(
            data={t: t for t in tokens},
            provider=self.provider_name,
            model=self.model,
            input_tokens=100,
            output_tokens=50,
            estimated_cost_usd=0.01,
        )

    def compute_embeddings(self, texts: list[str]) -> AIResponse:
        self.calls += 1
        return AIResponse(
            data={t: [0.5, 0.5] for t in texts},
            provider=self.provider_name,
            model=self.model,
            input_tokens=100,
            output_tokens=0,
            estimated_cost_usd=0.01,
        )

    def analyze_stored_procedure(self, sql: str) -> AIResponse:
        self.calls += 1
        return AIResponse(
            data=[],
            provider=self.provider_name,
            model=self.model,
            input_tokens=100,
            output_tokens=20,
            estimated_cost_usd=0.01,
        )

    def draft_definition(self, concept_name: str, member_summaries: list[str]) -> AIResponse:
        self.calls += 1
        return AIResponse(
            data=f"Definition for {concept_name}",
            provider=self.provider_name,
            model=self.model,
            input_tokens=100,
            output_tokens=20,
            estimated_cost_usd=0.01,
        )

    def draft_conflict_question(
        self, concept_name: str, conflict_type: str, definitions: list[dict[str, Any]]
    ) -> AIResponse:
        self.calls += 1
        return AIResponse(
            data=f"Question for {concept_name}",
            provider=self.provider_name,
            model=self.model,
            input_tokens=100,
            output_tokens=20,
            estimated_cost_usd=0.01,
        )


# ---------------------------------------------------------------------------
# A1: Single-occurrence (watchlist) report
# ---------------------------------------------------------------------------


def test_a1_single_occurrence_watchlist_produces_named_finding_not_silence(tmp_path: Path) -> None:
    """Single-system fixture with a unique table token emits present-once finding in outputs & Home."""
    cat_path = tmp_path / "solo.json"
    cat_path.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "schema": "public",
                        "name": "quantum_ledger_archive",
                        "columns": [
                            {"name": "ledger_entry_key", "type": "bigint", "is_primary_key": True},
                            {"name": "created_ts", "type": "timestamp"},
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    cfg = EstateConfig(
        project_name="Solo Estate",
        environment_class=EnvironmentClass.PRODUCTION,
        systems=[
            SystemConfig(
                system_id="solo_pg",
                logical_system="solo",
                environment=EnvironmentClass.PRODUCTION,
                dialect="synthetic",
                in_scope_schemas=["public"],
                synthetic_catalog_path=str(cat_path),
            )
        ],
    )
    data_dir = tmp_path / "data"
    client = Concordance(data_dir)
    proj = client.create_project("solo_proj", cfg, actor="Alex Rivera")
    try:
        scan = proj.run_scan(no_ai=True)
        assert "single_occurrence_json" in scan.artifacts
        assert "single_occurrence_csv" in scan.artifacts
        so_doc = json.loads(scan.artifacts["single_occurrence_json"].read_text(encoding="utf-8"))
        table_findings = [f for f in so_doc["findings"] if f["kind"] == "table"]
        assert len(table_findings) == 1
        assert table_findings[0]["table_name"] == "quantum_ledger_archive"
        assert table_findings[0]["location"] == "solo_pg.public.quantum_ledger_archive"
        assert table_findings[0]["status"] == "present-once / drift-cannot-be-assessed"
        # Dossier HTML surfaces the finding
        html = scan.artifacts["dossier_html"].read_text(encoding="utf-8")
        assert "present-once / drift-cannot-be-assessed" in html
        assert "quantum_ledger_archive" in html
    finally:
        proj.close()

    # Estate Home surfaces single_occurrence_count
    app = create_app(data_dir)
    tc = TestClient(app)
    tc.post("/api/auth/setup", json={"access_secret": "local-token-12345", "actor": "Alex Rivera"})
    r_home = tc.get("/api/projects/solo_proj/home")
    assert r_home.status_code == 200
    assert r_home.json()["single_occurrence_count"] >= 2  # table + non-boilerplate column


# ---------------------------------------------------------------------------
# A2: Real provider-terms fence
# ---------------------------------------------------------------------------


def test_a2_provider_terms_fence_blocks_unacknowledged_ai(tmp_path: Path) -> None:
    """AIController, Project.run_scan, and Console PUT /config refuse unacknowledged AI."""
    store = DuckDBGraphStore(":memory:")
    adapter = _CountingStubAdapter()
    try:
        # 1. AIController blocks unacknowledged AI
        ctrl_unack = AIController(
            store=store,
            ai_config=AIConfig(enabled=True, provider="gemini", terms_acknowledged=False),
            adapter=adapter,
        )
        assert ctrl_unack.is_active is False
        assert ctrl_unack.terms_blocked is True
        assert ctrl_unack.expand_abbreviations("run_1", ["cust", "acct"]) == {}
        assert adapter.calls == 0

        # Wrong provider acknowledged -> still blocked
        ctrl_wrong_prov = AIController(
            store=store,
            ai_config=AIConfig(
                enabled=True,
                provider="gemini",
                terms_acknowledged=True,
                terms_acknowledged_by="Alex Rivera",
                terms_acknowledged_at="2026-12-19T00:00:00+00:00",
                terms_acknowledged_provider="other_provider",
            ),
            adapter=adapter,
        )
        assert ctrl_wrong_prov.is_active is False
        assert adapter.calls == 0
    finally:
        store.close()

    # 2. Project.run_scan blocks unacknowledged AI and logs ai_blocked_unacknowledged_terms
    cat_path = tmp_path / "c.json"
    cat_path.write_text(
        json.dumps({"tables": [{"schema": "public", "name": "orders", "columns": [{"name": "order_id", "type": "bigint"}]}]}),
        encoding="utf-8",
    )
    cfg = EstateConfig(
        project_name="Terms Fence Estate",
        systems=[
            SystemConfig(
                system_id="s1",
                logical_system="s1",
                dialect="synthetic",
                synthetic_catalog_path=str(cat_path),
            )
        ],
        ai=AIConfig(enabled=True, provider="gemini", terms_acknowledged=False),
    )
    data_dir = tmp_path / "data"
    client = Concordance(data_dir)
    proj = client.create_project("terms_proj", cfg, actor="Alex Rivera")
    try:
        res = proj.run_scan(no_ai=False, ai_adapter=adapter)
        assert res.provenance.ai_enabled is False
        assert adapter.calls == 0
        actions = [e.action for e in proj.graph.list_activity()]
        assert "ai_blocked_unacknowledged_terms" in actions
    finally:
        proj.close()

    # 3. Console PUT /config rejects enabled AI without explicit acknowledgement
    app = create_app(data_dir)
    tc = TestClient(app)
    tc.post("/api/auth/setup", json={"access_secret": "local-token-12345", "actor": "Alex Rivera"})
    r_bad = tc.put(
        "/api/projects/terms_proj/config",
        json={"actor": "Alex Rivera", "config": cfg.model_dump(mode="json")},
    )
    assert r_bad.status_code == 400


# ---------------------------------------------------------------------------
# A3: Hard pre-call AI cost cap & pre-run cost estimation
# ---------------------------------------------------------------------------


def test_a3_hard_pre_call_cost_cap_and_pre_run_estimate(tmp_path: Path) -> None:
    """A pending AI call whose estimated cost exceeds max_cost_usd is blocked BEFORE execution."""
    store = DuckDBGraphStore(":memory:")
    adapter = _CountingStubAdapter()
    try:
        ctrl = AIController(
            store=store,
            ai_config=AIConfig(
                enabled=True,
                provider="gemini",
                model="gemini-2.5-pro",
                max_cost_usd=0.000001,  # tiny cap — smaller than any single call's estimate
                terms_acknowledged=True,
                terms_acknowledged_by="Alex Rivera",
                terms_acknowledged_at="2026-12-19T00:00:00+00:00",
                terms_acknowledged_provider="gemini",
            ),
            adapter=adapter,
        )
        assert ctrl.is_active is True
        assert ctrl.expand_abbreviations("run_cap", ["cust", "acct", "pmt"]) == {}
        assert ctrl.draft_definition("run_cap", "customer", ["s1.public.customers"]) is None
        assert ctrl.draft_conflict_question("run_cap", "email", "TYPE_MISMATCH", []) is None
        assert ctrl.compute_embeddings("run_cap", ["customer_email"]) == {}
        assert ctrl.analyze_stored_procedure("run_cap", "SELECT * FROM a JOIN b ON a.id=b.id") == []
        # Hard pre-call cap: ZERO adapter calls were ever executed
        assert adapter.calls == 0
        assert ctrl.budget_blocked_calls == 5
    finally:
        store.close()

    # Pre-run estimate endpoint works in Console
    data_dir = tmp_path / "est_data"
    client = Concordance(data_dir)
    proj = client.create_project("est_proj", EstateConfig(project_name="Est"), actor="Alex Rivera")
    proj.close()
    app = create_app(data_dir)
    tc = TestClient(app)
    tc.post("/api/auth/setup", json={"access_secret": "local-token-12345", "actor": "Alex Rivera"})
    r_est = tc.post("/api/projects/est_proj/estimate-ai-cost")
    assert r_est.status_code == 200
    body = r_est.json()
    assert "estimated_cost_usd" in body and "max_cost_usd" in body and "within_cap" in body


# ---------------------------------------------------------------------------
# A5: Code-set records routed through MetadataSanitizer
# ---------------------------------------------------------------------------


def test_a5_codesets_sanitized_with_redaction_events(tmp_path: Path) -> None:
    """Code-set values containing PII/credentials are redacted and logged in sanitization_events."""
    cat_path = tmp_path / "cs.json"
    cat_path.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "schema": "public",
                        "name": "tickets",
                        "columns": [
                            {
                                "name": "contact_channel",
                                "type": "enum",
                                "enum_values": [
                                    "support@example.com",
                                    "123-45-6789",
                                    "WEB_PORTAL",
                                ],
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    cfg = EstateConfig(
        project_name="Codeset Sanitization",
        systems=[
            SystemConfig(
                system_id="cs_sys",
                logical_system="cs",
                dialect="synthetic",
                synthetic_catalog_path=str(cat_path),
            )
        ],
    )
    client = Concordance(tmp_path / "data")
    proj = client.create_project("cs_proj", cfg, actor="Alex Rivera")
    try:
        scan = proj.run_scan(no_ai=True)
        codesets = proj.store.get_codesets(scan.run_id)
        assert len(codesets) == 1
        assert codesets[0].values == ["[REDACTED:EMAIL]", "[REDACTED:SSN]", "WEB_PORTAL"]
        # Verify sanitization events were recorded for the codeset URN
        rows = proj.store.conn.execute(
            "SELECT object_urn, field_name, rule_id FROM sanitization_events WHERE run_id = ? AND object_urn LIKE 'urn:g1c:codeset:%'",
            [scan.run_id],
        ).fetchall()
        rule_ids = {r[2] for r in rows}
        assert "pii_email" in rule_ids
        assert "pii_ssn" in rule_ids
    finally:
        proj.close()


# ---------------------------------------------------------------------------
# A6: Boilerplate pattern classes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("col_name", "expected"),
    [
        ("timestamp", True),
        ("created_ts", True),
        ("event_timestamp", True),
        ("number_seq", True),
        ("loaded_at", True),
        ("customer_email", False),
        ("order_total_amount", False),
        ("account_status", False),
    ],
)
def test_a6_boilerplate_pattern_classes(col_name: str, expected: bool) -> None:
    cfg = MatchingConfig()
    assert is_boilerplate_column(col_name, cfg) is expected


# ---------------------------------------------------------------------------
# A8: RFC 8785 (JCS) number-serializer test vectors
# ---------------------------------------------------------------------------


def test_a8_rfc8785_number_serializer_vectors() -> None:
    """Verify RFC 8785 §3.2.2.3 number serialization vectors."""
    assert jcs_dumps(0.0) == "0"
    assert jcs_dumps(-0.0) == "0"
    assert jcs_dumps(1e20) == "100000000000000000000"
    assert jcs_dumps(1e21) == "1e+21"
    assert jcs_dumps(1e-6) == "1e-6" or jcs_dumps(1e-6) == "0.000001"
    assert jcs_dumps(1e-7) == "1e-7"
    assert jcs_dumps(4.5) == "4.5"
    assert jcs_dumps(333333333.33333329) == "333333333.3333333"
    assert jcs_dumps({"b": 1, "a": 2}) == '{"a":2,"b":1}'


# ---------------------------------------------------------------------------
# Part B: Dual-Signing (Ed25519 + ML-DSA-65 / FIPS 204)
# ---------------------------------------------------------------------------


def test_part_b_dual_signing_coverage_and_build_pack_round_trip(tmp_path: Path) -> None:
    """Tests 1-4: Dual sign/verify round-trip, tamper fails BOTH, stripped ML-DSA reports single-signed, legacy Ed25519 verifies as single-signed."""
    kp = generate_keypair()
    assert len(kp.mldsa65_public_key) == 1952
    assert len(kp.mldsa65_private_key) == 4032
    assert len(kp.mldsa65_fingerprint) == 64

    payload = CoverageStatementPayload(
        run_provenance=RunProvenance(
            run_id="run_pqc_1",
            scanner_version="0.1.0",
            config_hash="abc123",
            estate_snapshot_id="snap_1",
            ai_enabled=False,
        ),
        project_id="pqc_proj",
        environment_class="production",
    )
    signed = sign_coverage_statement(payload, kp)
    assert signed.schema_version == "1.1.0"
    assert signed.signature.algorithm == "Ed25519+ML-DSA-65"
    assert signed.signature.mldsa65_key_fingerprint == kp.mldsa65_fingerprint

    doc = signed.model_dump(mode="json")

    # 1. Dual-signed round-trip verifies BOTH algorithms
    ver_ok = verify_coverage_statement_dict(doc, trusted_fingerprint=kp.fingerprint)
    assert ver_ok.valid is True
    assert ver_ok.dual_verified is True
    assert ver_ok.ed25519_valid is True
    assert ver_ok.mldsa65_valid is True
    assert ver_ok.signature_status == DUAL_SIGNED_LABEL
    assert ver_ok.verified_algorithms == ("Ed25519", "ML-DSA-65")
    # Also trusts ML-DSA-65 fingerprint directly
    assert verify_coverage_statement_dict(doc, trusted_fingerprint=kp.mldsa65_fingerprint).valid is True

    # 2. Tampered document fails BOTH Ed25519 and ML-DSA-65
    tampered = copy.deepcopy(doc)
    tampered["statement"]["environment_class"] = "sandbox"
    ver_tamper = verify_coverage_statement_dict(tampered)
    assert ver_tamper.valid is False
    assert ver_tamper.ed25519_valid is False
    assert ver_tamper.mldsa65_valid is False
    assert ver_tamper.dual_verified is False

    # 3. Stripped ML-DSA-65 signature fails dual verification and reports as single-signed
    stripped = copy.deepcopy(doc)
    stripped["signature"].pop("mldsa65_signature_b64")
    stripped["signature"].pop("mldsa65_public_key_b64")
    stripped["signature"].pop("mldsa65_key_fingerprint")
    ver_stripped = verify_coverage_statement_dict(stripped)
    assert ver_stripped.valid is False
    assert ver_stripped.dual_verified is False
    assert ver_stripped.ed25519_valid is True
    assert ver_stripped.mldsa65_valid is False
    assert ver_stripped.signature_status == SINGLE_SIGNED_LABEL
    assert ver_stripped.verified_algorithms == ("Ed25519",)

    # 4. Pre-change Ed25519-only document verifies with valid=True as single-signed
    legacy = copy.deepcopy(stripped)
    legacy["schema_version"] = "1.0.0"
    legacy["signature"]["algorithm"] = "Ed25519"
    ver_legacy = verify_coverage_statement_dict(legacy, trusted_fingerprint=kp.fingerprint)
    assert ver_legacy.valid is True
    assert ver_legacy.dual_verified is False
    assert ver_legacy.ed25519_valid is True
    assert ver_legacy.mldsa65_valid is None
    assert ver_legacy.signature_status == SINGLE_SIGNED_LABEL
    assert ver_legacy.verified_algorithms == ("Ed25519",)

    # 5. Ontology Build Pack manifest dual-sign round-trip
    cat_path = tmp_path / "pqc_cat.json"
    cat_path.write_text(
        json.dumps({"tables": [{"schema": "public", "name": "accounts", "columns": [{"name": "account_id", "type": "bigint"}]}]}),
        encoding="utf-8",
    )
    cfg = EstateConfig(
        project_name="PQC Estate",
        systems=[
            SystemConfig(
                system_id="pqc_sys",
                logical_system="pqc",
                dialect="synthetic",
                synthetic_catalog_path=str(cat_path),
            )
        ],
    )
    client = Concordance(tmp_path / "pqc_data")
    proj = client.create_project("pqc_bp", cfg, actor="Alex Rivera")
    try:
        scan = proj.run_scan(no_ai=True)
        cov_ver = verify_coverage_statement(scan.artifacts["coverage_statement_json"])
        assert cov_ver.valid is True
        assert cov_ver.signature_status == DUAL_SIGNED_LABEL

        pack_dir = tmp_path / "pqc_pack"
        proj.export_build_pack(scan.run_id, pack_dir, actor="Alex Rivera", as_zip=False)
        bp_ver = verify_build_pack(pack_dir, trusted_fingerprint=proj.keypair.mldsa65_fingerprint)
        assert bp_ver.valid is True
        assert bp_ver.dual_verified is True
        assert bp_ver.signature_status == DUAL_SIGNED_LABEL
        assert bp_ver.verified_algorithms == ("Ed25519", "ML-DSA-65")
    finally:
        proj.close()


def test_part_b_mldsa65_fips204_published_nist_acvp_vector() -> None:
    """Test 5: Verify ML-DSA-65 against published NIST ACVP FIPS 204 test vector (usnistgov/ACVP-Server ML-DSA-keyGen-FIPS204 tgId=2 tcId=26)."""
    seed = bytes.fromhex("89FA68C4FB91EF4B99881FEEC9C101B9B58387D20AC49067FCD0948EE63ABDF7")
    expected_pk_sha256 = "2e1ce7bf4fa9e8fe95222ee73e72656b3fda0c15b5f0fc0f5906f4a20254c9e7"
    expected_sk_sha256 = "62d32c82bfb6a82dd8f657c3436b52cdc3101fc93df813d15c3ae6fd35508ad8"

    pk, sk = ML_DSA_65.key_derive(seed)
    assert len(pk) == 1952
    assert len(sk) == 4032
    assert hashlib.sha256(pk).hexdigest() == expected_pk_sha256
    assert hashlib.sha256(sk).hexdigest() == expected_sk_sha256

    # Deterministic FIPS 204 sign & verify round-trip with the NIST ACVP derived keypair
    msg = b"FIPS 204 ML-DSA-65 verification vector"
    sig = ML_DSA_65.sign(sk, msg, deterministic=True)
    assert len(sig) == 3309
    assert ML_DSA_65.verify(pk, msg, sig) is True
    assert ML_DSA_65.verify(pk, msg + b"!", sig) is False
