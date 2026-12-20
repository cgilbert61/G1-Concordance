"""Free-text-only metadata sanitization for credentials and PII.

Hard invariant:
Sanitization applies to free-text fields ONLY (comments, descriptions, view SQL,
check clauses, enum values). It NEVER mutates structural identifiers (schema,
table, or column names such as `ssn` or `password_hash`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from g1_concordance.models import (
    CodeSetRecord,
    ConstraintRecord,
    DatasetRecord,
    FieldRecord,
    SanitizationEvent,
)


@dataclass(frozen=True)
class SanitizationRule:
    rule_id: str
    pattern: re.Pattern[str]
    replacement: str


DEFAULT_RULES: tuple[SanitizationRule, ...] = (
    SanitizationRule(
        "cred_pem_private_key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED:PRIVATE_KEY]",
    ),
    SanitizationRule(
        "cred_conn_uri",
        re.compile(r"\b(?:postgres(?:ql)?|mysql|mssql|mongodb|redis)://[^\s'\"<>]+", re.IGNORECASE),
        "[REDACTED:CONNECTION_URI]",
    ),
    SanitizationRule(
        "cred_google_api_key",
        re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b"),
        "[REDACTED:API_KEY]",
    ),
    SanitizationRule(
        "cred_aws_access_key",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        "[REDACTED:AWS_KEY]",
    ),
    SanitizationRule(
        "cred_bearer_token",
        re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
        "[REDACTED:BEARER_TOKEN]",
    ),
    SanitizationRule(
        "cred_inline_secret",
        re.compile(
            r"(?i)\b(?:password|passwd|pwd|api_key|apikey|secret|token)\s*[:=]\s*['\"]?[^\s'\",;]{6,}['\"]?"
        ),
        "[REDACTED:CREDENTIAL]",
    ),
    SanitizationRule(
        "pii_ssn",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        "[REDACTED:SSN]",
    ),
    SanitizationRule(
        "pii_email",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED:EMAIL]",
    ),
    SanitizationRule(
        "pii_credit_card",
        re.compile(r"\b(?:\d[ -]*?){13,16}\b"),
        "[REDACTED:CARD_NUMBER]",
    ),
    SanitizationRule(
        "pii_phone",
        re.compile(r"\b(?:\+1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b"),
        "[REDACTED:PHONE]",
    ),
)


class MetadataSanitizer:
    """Redacts credential-shaped and PII-shaped content from free-text fields only."""

    def __init__(self, rules: tuple[SanitizationRule, ...] = DEFAULT_RULES) -> None:
        self.rules = rules

    def sanitize_text(
        self,
        text: str | None,
        *,
        run_id: str,
        object_urn: str,
        field_name: str,
    ) -> tuple[str | None, list[SanitizationEvent]]:
        if not text:
            return text, []
        sanitized = text
        events: list[SanitizationEvent] = []
        for rule in self.rules:
            sanitized, count = rule.pattern.subn(rule.replacement, sanitized)
            if count > 0:
                events.append(
                    SanitizationEvent(
                        run_id=run_id,
                        object_urn=object_urn,
                        field_name=field_name,
                        rule_id=rule.rule_id,
                        redaction_count=count,
                    )
                )
        return sanitized, events

    def sanitize_dataset(
        self, dataset: DatasetRecord, run_id: str
    ) -> tuple[DatasetRecord, list[SanitizationEvent]]:
        events: list[SanitizationEvent] = []
        comment, ev1 = self.sanitize_text(
            dataset.comment, run_id=run_id, object_urn=dataset.dataset_urn, field_name="comment"
        )
        view_sql, ev2 = self.sanitize_text(
            dataset.view_sql, run_id=run_id, object_urn=dataset.dataset_urn, field_name="view_sql"
        )
        events.extend(ev1)
        events.extend(ev2)
        if not events:
            return dataset, []
        return dataset.model_copy(update={"comment": comment, "view_sql": view_sql}), events

    def sanitize_field(
        self, field: FieldRecord, run_id: str
    ) -> tuple[FieldRecord, list[SanitizationEvent]]:
        """Sanitize free-text comment and enum values; NEVER mutate column_name."""
        events: list[SanitizationEvent] = []
        comment, ev1 = self.sanitize_text(
            field.comment, run_id=run_id, object_urn=field.field_urn, field_name="comment"
        )
        events.extend(ev1)
        new_enums: list[str] = []
        for val in field.enum_values:
            clean_val, ev = self.sanitize_text(
                val, run_id=run_id, object_urn=field.field_urn, field_name="enum_values"
            )
            events.extend(ev)
            new_enums.append(clean_val or "")
        if not events:
            return field, []
        return field.model_copy(update={"comment": comment, "enum_values": new_enums}), events

    def sanitize_constraint(
        self, constraint: ConstraintRecord, run_id: str
    ) -> tuple[ConstraintRecord, list[SanitizationEvent]]:
        check_clause, events = self.sanitize_text(
            constraint.check_clause,
            run_id=run_id,
            object_urn=constraint.constraint_urn,
            field_name="check_clause",
        )
        if not events:
            return constraint, []
        return constraint.model_copy(update={"check_clause": check_clause}), events

    def sanitize_codeset(
        self, codeset: CodeSetRecord, run_id: str
    ) -> tuple[CodeSetRecord, list[SanitizationEvent]]:
        """Sanitize free-text code-set values; NEVER mutate URNs or structural identifiers."""
        events: list[SanitizationEvent] = []
        new_values: list[str] = []
        for val in codeset.values:
            clean_val, ev = self.sanitize_text(
                val,
                run_id=run_id,
                object_urn=codeset.codeset_urn,
                field_name="values",
            )
            events.extend(ev)
            new_values.append(clean_val or "")
        if not events:
            return codeset, []
        return codeset.model_copy(update={"values": new_values}), events
