"""Unit tests for M2: DuckDB GraphStore, migrations, URNs, JCS+Ed25519, secrets, auth, activity log."""

from __future__ import annotations

from pathlib import Path

import pytest

from g1_concordance.activity import ActivityLogger
from g1_concordance.models import (
    CanonicalType,
    CoverageState,
    CoverageStatementPayload,
    DatasetRecord,
    DecisionRecord,
    DecisionVerdict,
    FieldRecord,
    RunProvenance,
    SystemCoverageEntry,
    canonical_pair,
    urn_dataset,
    urn_field,
)
from g1_concordance.security import (
    ConsoleAuthManager,
    LocalSecretsStore,
    SecretsStoreError,
    jcs_dumps,
    load_or_create_project_keypair,
    rotate_project_keypair,
    sign_coverage_statement,
    verify_coverage_statement_dict,
)
from g1_concordance.storage import DuckDBGraphStore


def test_urn_stability_and_canonical_pair() -> None:
    d1 = urn_dataset("ERP_Prod", "Public", "Customers")
    d2 = urn_dataset("erp_prod", "public", "customers")
    assert d1 == d2 == "urn:g1c:dataset:erp_prod:public.customers"

    f1 = urn_field("erp_prod", "public", "customers", "customer_id")
    f2 = urn_field("crm_prod", "public", "accounts", "cust_id")
    assert canonical_pair(f1, f2) == canonical_pair(f2, f1)


def test_duckdb_migrations_and_crud(tmp_path: Path) -> None:
    db_file = tmp_path / "proj" / "graph.duckdb"
    store = DuckDBGraphStore(db_file)
    try:
        assert store.schema_version() == 2
        store.ensure_project("p1", "Test Estate", "production")
        prov = RunProvenance(
            run_id="run_001",
            scanner_version="0.1.0",
            config_hash="abc123",
            estate_snapshot_id="snap_001",
        )
        store.create_run("p1", prov)
        ds_urn = urn_dataset("sys1", "public", "customers")
        store.insert_datasets(
            "run_001",
            [
                DatasetRecord(
                    dataset_urn=ds_urn,
                    system_id="sys1",
                    logical_system="crm",
                    environment="production",
                    schema_name="public",
                    table_name="customers",
                    column_count=1,
                )
            ],
        )
        f_urn = urn_field("sys1", "public", "customers", "email")
        store.insert_fields(
            "run_001",
            [
                FieldRecord(
                    field_urn=f_urn,
                    dataset_urn=ds_urn,
                    system_id="sys1",
                    schema_name="public",
                    table_name="customers",
                    column_name="email",
                    raw_type="varchar(255)",
                    canonical_type=CanonicalType.STRING,
                    max_length=255,
                )
            ],
        )
        store.save_decision(
            DecisionRecord(
                decision_id="dec_1",
                urn_a=f_urn,
                urn_b="urn:g1c:field:sys2:public.users.email_addr",
                verdict=DecisionVerdict.SAME_CONCEPT,
                evidence_hash="evhash1",
                decider_name="Alex Rivera",
                rationale="Confirmed same business attribute",
            )
        )
        assert len(store.get_datasets("run_001")) == 1
        assert len(store.get_fields("run_001")) == 1
        assert len(store.list_decisions()) == 1
    finally:
        store.close()

    # Re-opening applies migrations idempotently without losing decisions
    store2 = DuckDBGraphStore(db_file)
    try:
        assert store2.schema_version() == 2
        assert len(store2.list_decisions()) == 1
    finally:
        store2.close()


def test_jcs_and_ed25519_signing_and_rotation(tmp_path: Path) -> None:
    assert jcs_dumps({"b": 1, "a": [2.0, True, None]}) == '{"a":[2,true,null],"b":1}'

    keys_dir = tmp_path / "keys"
    kp1 = load_or_create_project_keypair(keys_dir)
    payload = CoverageStatementPayload(
        run_provenance=RunProvenance(
            run_id="run_001",
            scanner_version="0.1.0",
            config_hash="cfg_hash",
            estate_snapshot_id="snap_1",
        ),
        project_id="proj_1",
        environment_class="production",
        systems=[
            SystemCoverageEntry(
                system_id="erp_prod",
                logical_system="erp",
                environment="production",
                state=CoverageState.SCANNED,
                read_only_verified=True,
                tables_extracted=10,
                columns_extracted=120,
            )
        ],
    )
    signed = sign_coverage_statement(payload, kp1)
    doc = signed.model_dump(mode="json")

    res = verify_coverage_statement_dict(doc, trusted_fingerprint=kp1.fingerprint)
    assert res.valid is True
    assert res.tamper_evident_ok is True
    assert res.trusted_fingerprint_matched is True

    # Tampering invalidates signature
    tampered = signed.model_dump(mode="json")
    tampered["statement"]["systems"][0]["tables_extracted"] = 999
    bad = verify_coverage_statement_dict(tampered)
    assert bad.valid is False
    assert bad.tamper_evident_ok is False

    # Key rotation keeps prior statement verifiable via embedded public key
    kp2, old_fp = rotate_project_keypair(keys_dir)
    assert old_fp == kp1.fingerprint
    assert kp2.fingerprint != kp1.fingerprint
    still_ok = verify_coverage_statement_dict(doc, trusted_fingerprint=kp1.fingerprint)
    assert still_ok.valid is True


def test_encrypted_secrets_store_and_headless_unlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_path = tmp_path / "secrets.enc"
    sec = LocalSecretsStore(store_path)
    sec.initialize("CorrectHorseBatteryStaple!")
    sec.set_secret("pg_erp", "s3cr3t_db_pass")
    assert sec.list_keys() == [{"name": "pg_erp", "configured": True}]
    assert "s3cr3t_db_pass" not in store_path.read_text(encoding="utf-8")

    # Wrong passphrase fails
    sec_wrong = LocalSecretsStore(store_path)
    with pytest.raises(SecretsStoreError):
        sec_wrong.unlock("wrong-passphrase")

    # Headless unlock via env var
    monkeypatch.setenv("G1C_SECRETS_PASSPHRASE", "CorrectHorseBatteryStaple!")
    sec_headless = LocalSecretsStore(store_path)
    meta = sec_headless.unlock_headless()
    assert meta.mode == "headless_env"
    assert sec_headless.resolve("store:pg_erp") == "s3cr3t_db_pass"

    # Environment variable reference resolution
    monkeypatch.setenv("TEST_TARGET_PASS", "from_env_val")
    assert sec_headless.resolve("env:TEST_TARGET_PASS") == "from_env_val"


def test_console_auth_and_activity_log(tmp_path: Path) -> None:
    auth = ConsoleAuthManager(tmp_path / "auth.json")
    assert not auth.is_initialized
    auth.initialize("StrongLocalConsoleToken!")
    assert auth.is_initialized
    assert auth.verify_secret("StrongLocalConsoleToken!")
    assert not auth.verify_secret("bad-token")

    tok = auth.issue_session_token()
    assert auth.verify_session_token(tok)
    assert not auth.verify_session_token(tok + "tamper")

    store = DuckDBGraphStore(":memory:")
    try:
        logger = ActivityLogger(store, "proj_1")
        with pytest.raises(ValueError):
            logger.record("scope_changed", "   ")
        entry = logger.record("read_only_override", "Jordan Lee", {"system_id": "erp_prod"})
        assert entry.actor == "Jordan Lee"
        assert len(logger.list_entries()) == 1
    finally:
        store.close()
