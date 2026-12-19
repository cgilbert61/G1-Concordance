"""Google Gemini reference adapter behind AIProviderAdapter.

API key is supplied at runtime only (never committed or persisted in repo).
Model is selectable per run via configuration. Respects configured HTTP(S) proxy.
"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from g1_concordance.ai.base import AIProviderAdapter, AIResponse

# Approximate per-1M-token USD pricing for conservative budget estimation
_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 5.00),
    "gemini-2.0-flash": (0.10, 0.40),
}
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
AVAILABLE_GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.0-flash",
]


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = _MODEL_PRICING_PER_1M.get(model, (0.25, 1.00))
    return round((input_tokens / 1_000_000) * in_rate + (output_tokens / 1_000_000) * out_rate, 6)


class GeminiProviderAdapter(AIProviderAdapter):
    """Reference Google Gemini adapter using HTTPS JSON API (proxy-aware, testable)."""

    provider_name = "gemini"
    adapter_version = "1.0.0"

    def __init__(
        self,
        model: str = DEFAULT_GEMINI_MODEL,
        *,
        api_key: str | None = None,
        http_proxy: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(model=model or DEFAULT_GEMINI_MODEL)
        self._api_key = api_key or os.environ.get("GEMINI_API_KEY")
        if not self._api_key:
            raise ValueError(
                "Gemini API key not supplied. Provide via local secrets store or GEMINI_API_KEY."
            )
        self._http_proxy = http_proxy
        self._transport = transport

    def _invoke(self, prompt: str, *, expect_json: bool = False) -> tuple[str, int, int]:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )
        body: dict[str, Any] = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.0},
        }
        if expect_json:
            body["generationConfig"]["responseMimeType"] = "application/json"

        client_kwargs: dict[str, Any] = {"timeout": 30.0}
        if self._http_proxy:
            client_kwargs["proxy"] = self._http_proxy
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        with httpx.Client(**client_kwargs) as client:
            resp = client.post(
                url,
                headers={"x-goog-api-key": self._api_key, "Content-Type": "application/json"},
                json=body,
            )
            resp.raise_for_status()
            payload = resp.json()

        candidates = payload.get("candidates") or []
        text = ""
        if candidates:
            parts = candidates[0].get("content", {}).get("parts") or []
            text = "".join(str(p.get("text", "")) for p in parts).strip()

        usage = payload.get("usageMetadata") or {}
        in_toks = int(usage.get("promptTokenCount") or estimate_tokens(prompt))
        out_toks = int(usage.get("candidatesTokenCount") or estimate_tokens(text))
        return text, in_toks, out_toks

    def expand_abbreviations(self, unique_tokens: list[str]) -> AIResponse:
        dedup = sorted(set(unique_tokens))
        prompt = (
            "Expand each database identifier abbreviation into a concise lowercase English word "
            "or snake_case phrase. Return ONLY a JSON object mapping token -> expansion. "
            "Omit tokens that are already full English words.\n"
            f"Tokens: {json.dumps(dedup)}"
        )
        text, in_toks, out_toks = self._invoke(prompt, expect_json=True)
        try:
            mapping = json.loads(text)
            if not isinstance(mapping, dict):
                mapping = {}
        except json.JSONDecodeError:
            mapping = {}
        clean_map = {str(k).lower(): str(v).lower() for k, v in mapping.items() if k and v}
        return AIResponse(
            data=clean_map,
            provider=self.provider_name,
            model=self.model,
            version=self.adapter_version,
            input_tokens=in_toks,
            output_tokens=out_toks,
            estimated_cost_usd=estimate_cost_usd(self.model, in_toks, out_toks),
        )

    def draft_definition(self, concept_name: str, member_summaries: list[str]) -> AIResponse:
        prompt = (
            f"Draft a concise one-sentence business definition for metadata concept '{concept_name}' "
            f"based solely on these schema members (do not invent facts):\n"
            f"{json.dumps(member_summaries[:20])}"
        )
        text, in_toks, out_toks = self._invoke(prompt, expect_json=False)
        return AIResponse(
            data=text.strip(),
            provider=self.provider_name,
            model=self.model,
            version=self.adapter_version,
            input_tokens=in_toks,
            output_tokens=out_toks,
            estimated_cost_usd=estimate_cost_usd(self.model, in_toks, out_toks),
        )

    def draft_conflict_question(
        self,
        concept_name: str,
        conflict_type: str,
        definitions: list[dict[str, Any]],
    ) -> AIResponse:
        prompt = (
            f"Write a single plain-language governance question for a named data owner to settle "
            f"this {conflict_type} conflict on concept '{concept_name}'. Do not decide the answer.\n"
            f"Definitions: {json.dumps(definitions[:10], sort_keys=True)}"
        )
        text, in_toks, out_toks = self._invoke(prompt, expect_json=False)
        return AIResponse(
            data=text.strip(),
            provider=self.provider_name,
            model=self.model,
            version=self.adapter_version,
            input_tokens=in_toks,
            output_tokens=out_toks,
            estimated_cost_usd=estimate_cost_usd(self.model, in_toks, out_toks),
        )

    def compute_embeddings(
        self, unique_texts: list[str], *, embedding_model: str = "text-embedding-004"
    ) -> AIResponse:
        """Job 2 (Phase 2): Batch-embed deduplicated names/contexts via Gemini Embeddings API."""
        dedup = sorted(set(unique_texts))
        if not dedup:
            return AIResponse(
                data={},
                provider=self.provider_name,
                model=embedding_model,
                version=self.adapter_version,
            )
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{embedding_model}:batchEmbedContents"
        )
        body = {
            "requests": [
                {
                    "model": f"models/{embedding_model}",
                    "content": {"parts": [{"text": t}]},
                }
                for t in dedup
            ]
        }
        client_kwargs: dict[str, Any] = {"timeout": 30.0}
        if self._http_proxy:
            client_kwargs["proxy"] = self._http_proxy
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        with httpx.Client(**client_kwargs) as client:
            resp = client.post(
                url,
                headers={"x-goog-api-key": self._api_key, "Content-Type": "application/json"},
                json=body,
            )
            resp.raise_for_status()
            payload = resp.json()

        raw_embeddings = payload.get("embeddings") or []
        vectors: dict[str, list[float]] = {}
        for text_item, emb in zip(dedup, raw_embeddings, strict=False):
            vals = emb.get("values") or []
            vectors[text_item] = [float(v) for v in vals]

        in_toks = sum(estimate_tokens(t) for t in dedup)
        return AIResponse(
            data=vectors,
            provider=self.provider_name,
            model=embedding_model,
            version=self.adapter_version,
            input_tokens=in_toks,
            output_tokens=0,
            estimated_cost_usd=round((in_toks / 1_000_000) * 0.025, 6),
        )

    def analyze_stored_procedure(self, sanitized_sql: str) -> AIResponse:
        """Job 3 (Phase 2): Extract candidate join/lineage relationships from sanitized SQL."""
        prompt = (
            "Analyze this sanitized stored procedure SQL and extract table-to-table join or "
            "data-flow relationships. Return ONLY a JSON list of objects with keys: "
            "'source_table', 'target_table', 'join_columns' (list of strings), 'edge_type' "
            "('STORED_PROC_JOIN' or 'STORED_PROC_FLOW'). Do not invent tables.\n"
            f"SQL:\n{sanitized_sql[:8000]}"
        )
        text, in_toks, out_toks = self._invoke(prompt, expect_json=True)
        try:
            parsed = json.loads(text)
            if not isinstance(parsed, list):
                parsed = []
        except json.JSONDecodeError:
            parsed = []
        return AIResponse(
            data=parsed,
            provider=self.provider_name,
            model=self.model,
            version=self.adapter_version,
            input_tokens=in_toks,
            output_tokens=out_toks,
            estimated_cost_usd=estimate_cost_usd(self.model, in_toks, out_toks),
        )
