"""AI Controller: fences, deduplication, pre-send sanitization, caching, cost caps & audit log."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from g1_concordance.ai.base import AIJobType, AIProviderAdapter
from g1_concordance.ai.gemini import estimate_cost_usd
from g1_concordance.models import AIAuditEntry, AIConfig
from g1_concordance.sanitization import MetadataSanitizer
from g1_concordance.security.jcs import jcs_dumps
from g1_concordance.storage.base import GraphStore


@dataclass
class CostEstimate:
    unique_tokens: int
    concept_count: int
    conflict_count: int
    estimated_input_tokens: int
    estimated_output_tokens: int
    estimated_cost_usd: float
    within_cap: bool
    max_cost_usd: float


def has_valid_terms_acknowledgement(
    ai_config: AIConfig,
    provider_name: str | None = None,
) -> bool:
    """Return True iff an explicit, named, timestamped provider-terms acknowledgement exists."""
    if not ai_config.terms_acknowledged:
        return False
    if not (ai_config.terms_acknowledged_by or "").strip():
        return False
    if not (ai_config.terms_acknowledged_at or "").strip():
        return False
    target_provider = (provider_name or ai_config.provider or "").strip().lower()
    ack_provider = (ai_config.terms_acknowledged_provider or "").strip().lower()
    if not ack_provider:
        return False
    if target_provider and ack_provider != target_provider:
        return False
    return True


class AIController:
    """Mediates all AI calls behind strict fences, caching, cost caps, and audit logging."""

    def __init__(
        self,
        store: GraphStore,
        ai_config: AIConfig,
        adapter: AIProviderAdapter | None = None,
        sanitizer: MetadataSanitizer | None = None,
    ) -> None:
        self.store = store
        self.ai_config = ai_config
        self.terms_blocked: bool = False
        if ai_config.enabled and adapter is not None:
            if has_valid_terms_acknowledgement(ai_config, adapter.provider_name):
                self.adapter: AIProviderAdapter | None = adapter
            else:
                self.adapter = None
                self.terms_blocked = True
        else:
            self.adapter = None
        self.sanitizer = sanitizer or MetadataSanitizer()
        self.spent_usd: float = 0.0
        self.calls_made: int = 0
        self.cache_hits: int = 0
        self.budget_blocked_calls: int = 0

    @property
    def is_active(self) -> bool:
        return bool(self.ai_config.enabled and self.adapter is not None and not self.terms_blocked)

    def estimate_scan_cost(
        self,
        *,
        unique_tokens: int,
        concept_count: int,
        conflict_count: int,
    ) -> CostEstimate:
        model = (self.adapter.model if self.adapter else self.ai_config.model) or "gemini-2.5-flash"
        in_toks = unique_tokens * 4 + concept_count * 120 + conflict_count * 180
        out_toks = unique_tokens * 3 + concept_count * 40 + conflict_count * 50
        est = estimate_cost_usd(model, in_toks, out_toks)
        return CostEstimate(
            unique_tokens=unique_tokens,
            concept_count=concept_count,
            conflict_count=conflict_count,
            estimated_input_tokens=in_toks,
            estimated_output_tokens=out_toks,
            estimated_cost_usd=est,
            within_cap=est <= self.ai_config.max_cost_usd,
            max_cost_usd=self.ai_config.max_cost_usd,
        )

    def _cache_key(self, job: AIJobType, payload: Any) -> str:
        assert self.adapter is not None
        raw = f"{job.value}|{self.adapter.provider_name}|{self.adapter.model}|{jcs_dumps(payload)}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _sanitize_payload(self, run_id: str, job: AIJobType, payload: Any) -> tuple[Any, int]:
        raw_json = jcs_dumps(payload)
        clean_json, events = self.sanitizer.sanitize_text(
            raw_json,
            run_id=run_id,
            object_urn=f"urn:g1c:ai_payload:{job.value}",
            field_name="ai_outbound_payload",
        )
        redactions = sum(e.redaction_count for e in events)
        if events:
            self.store.append_sanitization_events(events)
        return json.loads(clean_json or raw_json), redactions

    def _estimate_call_cost_usd(self, job: AIJobType, payload: Any) -> float:
        """Conservative pre-call USD estimate so max_cost_usd acts as a hard pre-call cap."""
        model = (self.adapter.model if self.adapter else self.ai_config.model) or "gemini-2.5-flash"
        raw = jcs_dumps(payload)
        est_in = max(32, len(raw) // 4 + 32)
        if job == AIJobType.COMPUTE_EMBEDDINGS:
            est_out = 0
        elif job in (AIJobType.DRAFT_DEFINITION, AIJobType.DRAFT_CONFLICT_QUESTION):
            est_out = 64
        else:
            est_out = max(32, est_in // 2)
        return estimate_cost_usd(model, est_in, est_out)

    def _budget_allows(self, next_est_usd: float = 0.0) -> bool:
        allowed = (self.spent_usd + next_est_usd) <= self.ai_config.max_cost_usd
        if not allowed:
            self.budget_blocked_calls += 1
        return allowed

    def expand_abbreviations(self, run_id: str, raw_tokens: list[str]) -> dict[str, str]:
        if not self.is_active or self.adapter is None:
            return {}
        dedup = sorted({t.strip().lower() for t in raw_tokens if len(t.strip()) >= 2})
        if not dedup:
            return {}
        sanitized_tokens, redactions = self._sanitize_payload(
            run_id, AIJobType.EXPAND_ABBREVIATIONS, dedup
        )
        ckey = self._cache_key(AIJobType.EXPAND_ABBREVIATIONS, sanitized_tokens)
        cached = self.store.get_ai_cache(ckey)
        if cached is not None:
            self.cache_hits += 1
            self.store.append_ai_audit(
                AIAuditEntry(
                    run_id=run_id,
                    job_type=AIJobType.EXPAND_ABBREVIATIONS.value,
                    provider=self.adapter.provider_name,
                    model=self.adapter.model,
                    payload_json=jcs_dumps(sanitized_tokens),
                    redactions_applied=redactions,
                    cached=True,
                )
            )
            return dict(json.loads(cached))

        pending_est = self._estimate_call_cost_usd(AIJobType.EXPAND_ABBREVIATIONS, sanitized_tokens)
        if not self._budget_allows(pending_est):
            return {}

        resp = self.adapter.expand_abbreviations(sanitized_tokens)
        self.spent_usd += resp.estimated_cost_usd
        self.calls_made += 1
        self.store.set_ai_cache(
            ckey,
            AIJobType.EXPAND_ABBREVIATIONS.value,
            resp.provider,
            resp.model,
            json.dumps(resp.data, sort_keys=True),
        )
        self.store.append_ai_audit(
            AIAuditEntry(
                run_id=run_id,
                job_type=AIJobType.EXPAND_ABBREVIATIONS.value,
                provider=resp.provider,
                model=resp.model,
                payload_json=jcs_dumps(sanitized_tokens),
                redactions_applied=redactions,
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                estimated_cost_usd=resp.estimated_cost_usd,
                cached=False,
            )
        )
        return dict(resp.data)

    def draft_definition(
        self, run_id: str, concept_name: str, member_summaries: list[str]
    ) -> str | None:
        if not self.is_active or self.adapter is None:
            return None
        dedup_members = sorted(set(member_summaries))
        payload = {"concept_name": concept_name, "members": dedup_members}
        clean_payload, redactions = self._sanitize_payload(
            run_id, AIJobType.DRAFT_DEFINITION, payload
        )
        ckey = self._cache_key(AIJobType.DRAFT_DEFINITION, clean_payload)
        cached = self.store.get_ai_cache(ckey)
        if cached is not None:
            self.cache_hits += 1
            self.store.append_ai_audit(
                AIAuditEntry(
                    run_id=run_id,
                    job_type=AIJobType.DRAFT_DEFINITION.value,
                    provider=self.adapter.provider_name,
                    model=self.adapter.model,
                    payload_json=jcs_dumps(clean_payload),
                    redactions_applied=redactions,
                    cached=True,
                )
            )
            return str(json.loads(cached))

        pending_est = self._estimate_call_cost_usd(AIJobType.DRAFT_DEFINITION, clean_payload)
        if not self._budget_allows(pending_est):
            return None

        resp = self.adapter.draft_definition(
            clean_payload["concept_name"], clean_payload["members"]
        )
        self.spent_usd += resp.estimated_cost_usd
        self.calls_made += 1
        self.store.set_ai_cache(
            ckey,
            AIJobType.DRAFT_DEFINITION.value,
            resp.provider,
            resp.model,
            json.dumps(resp.data),
        )
        self.store.append_ai_audit(
            AIAuditEntry(
                run_id=run_id,
                job_type=AIJobType.DRAFT_DEFINITION.value,
                provider=resp.provider,
                model=resp.model,
                payload_json=jcs_dumps(clean_payload),
                redactions_applied=redactions,
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                estimated_cost_usd=resp.estimated_cost_usd,
                cached=False,
            )
        )
        return str(resp.data) if resp.data else None

    def draft_conflict_question(
        self,
        run_id: str,
        concept_name: str,
        conflict_type: str,
        definitions: list[dict[str, Any]],
    ) -> str | None:
        if not self.is_active or self.adapter is None:
            return None
        payload = {
            "concept_name": concept_name,
            "conflict_type": conflict_type,
            "definitions": definitions,
        }
        clean_payload, redactions = self._sanitize_payload(
            run_id, AIJobType.DRAFT_CONFLICT_QUESTION, payload
        )
        ckey = self._cache_key(AIJobType.DRAFT_CONFLICT_QUESTION, clean_payload)
        cached = self.store.get_ai_cache(ckey)
        if cached is not None:
            self.cache_hits += 1
            self.store.append_ai_audit(
                AIAuditEntry(
                    run_id=run_id,
                    job_type=AIJobType.DRAFT_CONFLICT_QUESTION.value,
                    provider=self.adapter.provider_name,
                    model=self.adapter.model,
                    payload_json=jcs_dumps(clean_payload),
                    redactions_applied=redactions,
                    cached=True,
                )
            )
            return str(json.loads(cached))

        pending_est = self._estimate_call_cost_usd(AIJobType.DRAFT_CONFLICT_QUESTION, clean_payload)
        if not self._budget_allows(pending_est):
            return None

        resp = self.adapter.draft_conflict_question(
            clean_payload["concept_name"],
            clean_payload["conflict_type"],
            clean_payload["definitions"],
        )
        self.spent_usd += resp.estimated_cost_usd
        self.calls_made += 1
        self.store.set_ai_cache(
            ckey,
            AIJobType.DRAFT_CONFLICT_QUESTION.value,
            resp.provider,
            resp.model,
            json.dumps(resp.data),
        )
        self.store.append_ai_audit(
            AIAuditEntry(
                run_id=run_id,
                job_type=AIJobType.DRAFT_CONFLICT_QUESTION.value,
                provider=resp.provider,
                model=resp.model,
                payload_json=jcs_dumps(clean_payload),
                redactions_applied=redactions,
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                estimated_cost_usd=resp.estimated_cost_usd,
                cached=False,
            )
        )
        return str(resp.data) if resp.data else None

    def compute_embeddings(self, run_id: str, raw_texts: list[str]) -> dict[str, list[float]]:
        """Job 2 (Phase 2): Compute cached, audited embeddings on deduplicated vocabulary."""
        if not self.is_active or self.adapter is None:
            return {}
        dedup = sorted({t.strip() for t in raw_texts if t.strip()})
        if not dedup:
            return {}
        clean_texts, redactions = self._sanitize_payload(
            run_id, AIJobType.COMPUTE_EMBEDDINGS, dedup
        )
        ckey = self._cache_key(AIJobType.COMPUTE_EMBEDDINGS, clean_texts)
        cached = self.store.get_ai_cache(ckey)
        if cached is not None:
            self.cache_hits += 1
            self.store.append_ai_audit(
                AIAuditEntry(
                    run_id=run_id,
                    job_type=AIJobType.COMPUTE_EMBEDDINGS.value,
                    provider=self.adapter.provider_name,
                    model=self.adapter.model,
                    payload_json=jcs_dumps(clean_texts),
                    redactions_applied=redactions,
                    cached=True,
                )
            )
            return dict(json.loads(cached))

        pending_est = self._estimate_call_cost_usd(AIJobType.COMPUTE_EMBEDDINGS, clean_texts)
        if not self._budget_allows(pending_est):
            return {}

        resp = self.adapter.compute_embeddings(clean_texts)
        self.spent_usd += resp.estimated_cost_usd
        self.calls_made += 1
        self.store.set_ai_cache(
            ckey,
            AIJobType.COMPUTE_EMBEDDINGS.value,
            resp.provider,
            resp.model,
            json.dumps(resp.data, sort_keys=True),
        )
        self.store.append_ai_audit(
            AIAuditEntry(
                run_id=run_id,
                job_type=AIJobType.COMPUTE_EMBEDDINGS.value,
                provider=resp.provider,
                model=resp.model,
                payload_json=jcs_dumps(clean_texts),
                redactions_applied=redactions,
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                estimated_cost_usd=resp.estimated_cost_usd,
                cached=False,
            )
        )
        return dict(resp.data)

    def analyze_stored_procedure(
        self, run_id: str, procedure_sql: str
    ) -> list[dict[str, Any]]:
        """Job 3 (Phase 2): Sanitize, cache, audit, and analyze stored-procedure SQL."""
        if not self.is_active or self.adapter is None or not procedure_sql.strip():
            return []
        clean_sql, redactions = self._sanitize_payload(
            run_id, AIJobType.ANALYZE_STORED_PROCEDURE, procedure_sql
        )
        ckey = self._cache_key(AIJobType.ANALYZE_STORED_PROCEDURE, clean_sql)
        cached = self.store.get_ai_cache(ckey)
        if cached is not None:
            self.cache_hits += 1
            self.store.append_ai_audit(
                AIAuditEntry(
                    run_id=run_id,
                    job_type=AIJobType.ANALYZE_STORED_PROCEDURE.value,
                    provider=self.adapter.provider_name,
                    model=self.adapter.model,
                    payload_json=jcs_dumps({"sql": clean_sql}),
                    redactions_applied=redactions,
                    cached=True,
                )
            )
            return list(json.loads(cached))

        pending_est = self._estimate_call_cost_usd(AIJobType.ANALYZE_STORED_PROCEDURE, clean_sql)
        if not self._budget_allows(pending_est):
            return []

        resp = self.adapter.analyze_stored_procedure(str(clean_sql))
        self.spent_usd += resp.estimated_cost_usd
        self.calls_made += 1
        self.store.set_ai_cache(
            ckey,
            AIJobType.ANALYZE_STORED_PROCEDURE.value,
            resp.provider,
            resp.model,
            json.dumps(resp.data, sort_keys=True),
        )
        self.store.append_ai_audit(
            AIAuditEntry(
                run_id=run_id,
                job_type=AIJobType.ANALYZE_STORED_PROCEDURE.value,
                provider=resp.provider,
                model=resp.model,
                payload_json=jcs_dumps({"sql": clean_sql}),
                redactions_applied=redactions,
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                estimated_cost_usd=resp.estimated_cost_usd,
                cached=False,
            )
        )
        return list(resp.data)
