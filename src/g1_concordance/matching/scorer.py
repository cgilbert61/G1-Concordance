"""Deterministic pairwise similarity scoring with full per-signal evidence."""

from __future__ import annotations

import math

from g1_concordance.models import (
    CanonicalType,
    ConceptTier,
    DatasetRecord,
    FieldRecord,
    PairEvidence,
    PairScore,
    ScorerWeights,
    canonical_pair,
)
from g1_concordance.normalization import tokenize_identifier


def cosine_similarity(vec_a: list[float] | None, vec_b: list[float] | None) -> float:
    """Deterministic cosine similarity clamped to [0.0, 1.0]."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return round(max(0.0, min(1.0, dot / (norm_a * norm_b))), 6)

_COMPATIBLE_TYPES: set[frozenset[CanonicalType]] = {
    frozenset({CanonicalType.INTEGER, CanonicalType.DECIMAL}),
    frozenset({CanonicalType.DATE, CanonicalType.TIMESTAMP}),
    frozenset({CanonicalType.UUID, CanonicalType.STRING}),
    frozenset({CanonicalType.ENUM, CanonicalType.STRING}),
}


def jaro_winkler(s1: str, s2: str, prefix_weight: float = 0.1) -> float:
    """Pure-Python deterministic Jaro-Winkler string similarity in [0.0, 1.0]."""
    if s1 == s2:
        return 1.0
    len1, len2 = len(s1), len(s2)
    if len1 == 0 or len2 == 0:
        return 0.0

    match_dist = max(len1, len2) // 2 - 1
    if match_dist < 0:
        match_dist = 0

    s1_matches = [False] * len1
    s2_matches = [False] * len2
    matches = 0
    for i in range(len1):
        start = max(0, i - match_dist)
        end = min(i + match_dist + 1, len2)
        for j in range(start, end):
            if not s2_matches[j] and s1[i] == s2[j]:
                s1_matches[i] = True
                s2_matches[j] = True
                matches += 1
                break

    if matches == 0:
        return 0.0

    transpositions = 0
    k = 0
    for i in range(len1):
        if s1_matches[i]:
            while not s2_matches[k]:
                k += 1
            if s1[i] != s2[k]:
                transpositions += 1
            k += 1

    jaro = (matches / len1 + matches / len2 + (matches - transpositions / 2) / matches) / 3.0
    prefix = 0
    for c1, c2 in zip(s1[:4], s2[:4], strict=False):
        if c1 == c2:
            prefix += 1
        else:
            break
    return min(1.0, jaro + prefix * prefix_weight * (1.0 - jaro))


def token_jaccard(tokens_a: list[str], tokens_b: list[str]) -> float:
    set_a, set_b = set(tokens_a), set(tokens_b)
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


def name_similarity(tokens_a: list[str], tokens_b: list[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    jac = token_jaccard(tokens_a, tokens_b)
    jw = jaro_winkler("_".join(tokens_a), "_".join(tokens_b))
    # Weighted blend favoring token overlap while handling minor spelling variations
    return round(0.65 * jac + 0.35 * jw, 6)


def type_compatibility(type_a: CanonicalType, type_b: CanonicalType) -> float:
    if type_a == type_b:
        return 1.0
    if frozenset({type_a, type_b}) in _COMPATIBLE_TYPES:
        return 0.7
    return 0.0


def key_alignment(f_a: FieldRecord, f_b: FieldRecord) -> float:
    matches = 0
    total = 3
    if f_a.is_primary_key == f_b.is_primary_key:
        matches += 1
    if f_a.is_foreign_key == f_b.is_foreign_key:
        matches += 1
    if f_a.is_unique == f_b.is_unique:
        matches += 1
    return round(matches / total, 6)


def score_entity_pair(
    ds_a: DatasetRecord,
    ds_b: DatasetRecord,
    col_tokens_a: set[str],
    col_tokens_b: set[str],
    pk_tokens_a: set[str],
    pk_tokens_b: set[str],
    *,
    extra_abbreviations: dict[str, str] | None = None,
    reduced_signal: bool = True,
    ai_provider: str | None = None,
    ai_model: str | None = None,
) -> PairScore:
    """Compute evidence-bearing match score between two tables/datasets."""
    toks_a = tokenize_identifier(ds_a.table_name, extra_abbreviations)
    toks_b = tokenize_identifier(ds_b.table_name, extra_abbreviations)
    n_score = name_similarity(toks_a, toks_b)

    if col_tokens_a and col_tokens_b:
        c_score = round(len(col_tokens_a & col_tokens_b) / len(col_tokens_a | col_tokens_b), 6)
    else:
        c_score = 0.0

    if pk_tokens_a and pk_tokens_b:
        k_score = round(len(pk_tokens_a & pk_tokens_b) / len(pk_tokens_a | pk_tokens_b), 6)
    else:
        k_score = 0.0

    # Conservative false-merge protection: re-weight only over available signals
    if col_tokens_a and col_tokens_b:
        if pk_tokens_a and pk_tokens_b:
            total = 0.58 * n_score + 0.30 * c_score + 0.12 * k_score
        else:
            total = 0.62 * n_score + 0.38 * c_score
    else:
        total = n_score
    if n_score < 0.40 and c_score < 0.60:
        total = min(total, 0.45)

    u_a, u_b = canonical_pair(ds_a.dataset_urn, ds_b.dataset_urn)
    return PairScore(
        urn_a=u_a,
        urn_b=u_b,
        tier=ConceptTier.ENTITY,
        score=round(min(1.0, max(0.0, total)), 6),
        reduced_signal=reduced_signal,
        evidence=PairEvidence(
            name_score=n_score,
            type_score=1.0,
            key_score=k_score,
            context_score=c_score,
            expanded_tokens_a=toks_a,
            expanded_tokens_b=toks_b,
            notes=[f"entity_match:{ds_a.table_name}<->{ds_b.table_name}"],
            ai_generated=bool(extra_abbreviations and ai_provider),
            ai_provider=ai_provider if extra_abbreviations else None,
            ai_model=ai_model if extra_abbreviations else None,
        ),
    )


def score_attribute_pair(
    f_a: FieldRecord,
    f_b: FieldRecord,
    *,
    same_entity_cluster: bool,
    extra_abbreviations: dict[str, str] | None = None,
    reduced_signal: bool = True,
    ai_provider: str | None = None,
    ai_model: str | None = None,
    join_graph_score: float = 0.0,
    embedding_score: float = 0.0,
    value_overlap_score: float = 0.0,
    weights: ScorerWeights | None = None,
) -> PairScore:
    """Compute evidence-bearing match score between two non-boilerplate columns."""
    toks_a = tokenize_identifier(f_a.column_name, extra_abbreviations)
    toks_b = tokenize_identifier(f_b.column_name, extra_abbreviations)
    n_score = name_similarity(toks_a, toks_b)
    t_score = type_compatibility(f_a.canonical_type, f_b.canonical_type)
    k_score = key_alignment(f_a, f_b)

    if same_entity_cluster:
        c_score = 1.0
    else:
        tbl_a = tokenize_identifier(f_a.table_name, extra_abbreviations)
        tbl_b = tokenize_identifier(f_b.table_name, extra_abbreviations)
        c_score = round(0.6 * token_jaccard(tbl_a, tbl_b), 6)

    w = weights or ScorerWeights()
    active_num = (
        w.name_weight * n_score
        + w.type_weight * t_score
        + w.key_weight * k_score
        + w.context_weight * c_score
    )
    active_den = w.name_weight + w.type_weight + w.key_weight + w.context_weight

    if join_graph_score > 0.0:
        jw_w = w.join_weight if w.join_weight > 0.0 else 0.12
        active_num += jw_w * join_graph_score
        active_den += jw_w
    if embedding_score > 0.0:
        ew = w.embedding_weight if w.embedding_weight > 0.0 else 0.15
        active_num += ew * embedding_score
        active_den += ew
    if value_overlap_score > 0.0:
        vw = w.value_overlap_weight if w.value_overlap_weight > 0.0 else 0.18
        active_num += vw * value_overlap_score
        active_den += vw

    total = active_num / active_den if active_den > 0 else 0.0

    # False-merge asymmetry guard: dissimilar column names require strong value/embedding corroboration
    if n_score < 0.50 and value_overlap_score < 0.70 and embedding_score < 0.85:
        total = min(total, 0.50)

    u_a, u_b = canonical_pair(f_a.field_urn, f_b.field_urn)
    return PairScore(
        urn_a=u_a,
        urn_b=u_b,
        tier=ConceptTier.ATTRIBUTE,
        score=round(min(1.0, max(0.0, total)), 6),
        reduced_signal=reduced_signal,
        evidence=PairEvidence(
            name_score=n_score,
            type_score=t_score,
            key_score=k_score,
            context_score=c_score,
            join_graph_score=round(join_graph_score, 6),
            embedding_score=round(embedding_score, 6),
            value_overlap_score=round(value_overlap_score, 6),
            expanded_tokens_a=toks_a,
            expanded_tokens_b=toks_b,
            notes=[
                f"attribute_match:{f_a.column_name}({f_a.canonical_type.value})"
                f"<->{f_b.column_name}({f_b.canonical_type.value})"
            ],
            ai_generated=bool((extra_abbreviations or embedding_score > 0.0) and ai_provider),
            ai_provider=ai_provider if (extra_abbreviations or embedding_score > 0.0) else None,
            ai_model=ai_model if (extra_abbreviations or embedding_score > 0.0) else None,
        ),
    )
