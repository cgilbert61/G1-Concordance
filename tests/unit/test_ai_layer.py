"""Unit tests for M5: 5-job AI interface, Gemini mock transport, caching, cost cap & audit log."""

from __future__ import annotations

import json

import httpx

from g1_concordance.ai import (
    AIController,
    GeminiProviderAdapter,
)
from g1_concordance.models import AIConfig
from g1_concordance.storage import DuckDBGraphStore


def _make_mock_gemini(responses: list[str]) -> GeminiProviderAdapter:
    call_idx = {"i": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        idx = min(call_idx["i"], len(responses) - 1)
        call_idx["i"] += 1
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": responses[idx]}]}}],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 25},
            },
        )

    transport = httpx.MockTransport(handler)
    return GeminiProviderAdapter(
        model="gemini-2.5-flash",
        api_key="EXAMPLE_PLACEHOLDER_KEY_FOR_MOCK_ONLY",
        transport=transport,
    )


def test_ai_controller_deduplication_caching_audit_and_sanitization() -> None:
    store = DuckDBGraphStore(":memory:")
    try:
        adapter = _make_mock_gemini(
            [
                json.dumps({"mndt": "mandate", "princ": "principal"}),
                "Represents a customer mandate authorizing delegated actions.",
                "Which canonical length should govern customer email across CRM and ERP?",
            ]
        )
        ctrl = AIController(
            store=store,
            ai_config=AIConfig(
                enabled=True,
                provider="gemini",
                model="gemini-2.5-flash",
                max_cost_usd=0.50,
                terms_acknowledged=True,
                terms_acknowledged_by="Alex Rivera",
                terms_acknowledged_at="2026-12-19T00:00:00+00:00",
                terms_acknowledged_provider="gemini",
            ),
            adapter=adapter,
        )
        # Job 1: deduplicates tokens + caches second call
        res1 = ctrl.expand_abbreviations("run_1", ["mndt", "princ", "mndt", "PRINC"])
        assert res1 == {"mndt": "mandate", "princ": "principal"}
        assert ctrl.calls_made == 1

        res2 = ctrl.expand_abbreviations("run_1", ["princ", "mndt"])
        assert res2 == res1
        assert ctrl.calls_made == 1
        assert ctrl.cache_hits == 1

        # Job 4: definition drafting sanitizes PII before send
        defn = ctrl.draft_definition(
            "run_1", "mandate", ["erp.mandates (owner: alice@example.com)"]
        )
        assert defn is not None and "mandate" in defn.lower()

        # Job 5: conflict question drafting
        q = ctrl.draft_conflict_question(
            "run_1", "email", "LENGTH_MISMATCH", [{"system": "erp", "len": 120}]
        )
        assert q is not None and "length" in q.lower()

        # Audit log recorded every outbound & cached call, with PII redacted
        audit = store.list_ai_audit("run_1")
        assert len(audit) == 4
        assert all("alice@example.com" not in e.payload_json for e in audit)
        assert any(e.redactions_applied >= 1 for e in audit)
    finally:
        store.close()


def test_ai_cost_cap_and_no_ai_mode() -> None:
    store = DuckDBGraphStore(":memory:")
    try:
        # No-AI mode makes zero calls
        ctrl_off = AIController(store=store, ai_config=AIConfig(enabled=False))
        assert not ctrl_off.is_active
        assert ctrl_off.expand_abbreviations("run_noai", ["cust"]) == {}
        assert store.list_ai_audit("run_noai") == []

        # Zero cost cap blocks paid calls after estimate
        adapter = _make_mock_gemini([json.dumps({"x": "y"})])
        ctrl_cap = AIController(
            store=store,
            ai_config=AIConfig(enabled=True, provider="gemini", max_cost_usd=0.0),
            adapter=adapter,
        )
        est = ctrl_cap.estimate_scan_cost(unique_tokens=100, concept_count=10, conflict_count=5)
        assert est.within_cap is False
    finally:
        store.close()
