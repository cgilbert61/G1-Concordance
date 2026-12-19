"""End-to-end two-tier matching, cohesion clustering, conflict detection & blast radius engine."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from g1_concordance.matching.clustering import cluster_with_cohesion
from g1_concordance.matching.scorer import (
    cosine_similarity,
    score_attribute_pair,
    score_entity_pair,
)
from g1_concordance.models import (
    ConceptMember,
    ConceptRecord,
    ConceptTier,
    ConflictRecord,
    DatasetRecord,
    DecisionRecord,
    DecisionVerdict,
    FieldRecord,
    LineageEdge,
    MatchingConfig,
    PairScore,
    ProfileSketchRecord,
    ScorerWeights,
    canonical_pair,
    urn_concept,
)
from g1_concordance.normalization import tokenize_identifier
from g1_concordance.security.jcs import jcs_dumps_bytes

MAX_BLOCK_SIZE = 120


@dataclass
class MatchingResult:
    pair_scores: list[PairScore] = field(default_factory=list)
    concepts: list[ConceptRecord] = field(default_factory=list)
    conflicts: list[ConflictRecord] = field(default_factory=list)
    orphan_datasets: list[DatasetRecord] = field(default_factory=list)
    orphan_fields: list[FieldRecord] = field(default_factory=list)
    boilerplate_fields: list[FieldRecord] = field(default_factory=list)
    reopened_decision_ids: list[str] = field(default_factory=list)


def _best_concept_name(raw_names: list[str], extra_abbrevs: dict[str, str] | None = None) -> str:
    token_counts: Counter[str] = Counter()
    for name in raw_names:
        for tok in tokenize_identifier(name, extra_abbrevs):
            token_counts[tok] += 1
    if not token_counts:
        return sorted(raw_names)[0]
    # Deterministic canonical name: most common normalized tokens
    top_tokens = sorted(token_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:2]
    return "_".join(tok for tok, _ in top_tokens)


def _compute_blast_radius(
    member_dataset_urns: set[str],
    lineage_edges: list[LineageEdge],
) -> int:
    """Blast radius: count of structural dependents re-weighted by observed joins and reports."""
    structural_dependents: set[str] = set()
    behavior_bonus = 0
    for edge in lineage_edges:
        touches = (
            edge.target_urn in member_dataset_urns and edge.source_urn not in member_dataset_urns
        ) or (
            edge.source_urn in member_dataset_urns and edge.target_urn not in member_dataset_urns
        )
        if not touches:
            continue
        if edge.edge_type in {"OBSERVED_JOIN", "STORED_PROC_JOIN", "STORED_PROC_FLOW"}:
            # Re-weight observed joins (log-bounded integer boost so structural scale stays legible)
            w = max(1.0, float(edge.weight))
            report_boost = int(edge.metadata.get("report_queries", 0))
            behavior_bonus += min(10, max(1, int(round(w ** 0.5)))) + report_boost
        else:
            structural_dependents.add(edge.edge_urn)
    return len(structural_dependents) + behavior_bonus


def _evidence_hash(definitions: list[dict[str, object]]) -> str:
    return hashlib.sha256(jcs_dumps_bytes(definitions)).hexdigest()[:24]


def _generate_conflicts_for_attribute_concept(
    concept: ConceptRecord,
    fields_by_urn: dict[str, FieldRecord],
    datasets_by_urn: dict[str, DatasetRecord],
    lineage_edges: list[LineageEdge],
) -> list[ConflictRecord]:
    members = [fields_by_urn[m.member_urn] for m in concept.members if m.member_urn in fields_by_urn]
    if len(members) < 2:
        return []

    member_ds_urns = {f.dataset_urn for f in members}
    blast_radius = _compute_blast_radius(member_ds_urns, lineage_edges)
    owners = sorted({datasets_by_urn[u].owner for u in member_ds_urns if u in datasets_by_urn and datasets_by_urn[u].owner})
    owner = ", ".join(owners) if owners else None

    pairs = sorted(
        {
            canonical_pair(members[i].field_urn, members[j].field_urn)
            for i in range(len(members))
            for j in range(i + 1, len(members))
        }
    )

    definitions = [
        {
            "field_urn": f.field_urn,
            "system_id": f.system_id,
            "table": f"{f.schema_name}.{f.table_name}",
            "column": f.column_name,
            "raw_type": f.raw_type,
            "canonical_type": f.canonical_type.value,
            "max_length": f.max_length,
            "numeric_precision": f.numeric_precision,
            "numeric_scale": f.numeric_scale,
            "nullable": f.nullable,
            "is_primary_key": f.is_primary_key,
            "is_unique": f.is_unique,
            "enum_values": sorted(f.enum_values),
        }
        for f in sorted(members, key=lambda x: x.field_urn)
    ]
    ev_hash = _evidence_hash(definitions)
    conflicts: list[ConflictRecord] = []

    def _add(conflict_type: str, question: str) -> None:
        cid = hashlib.sha256(f"{concept.concept_urn}:{conflict_type}:{ev_hash}".encode()).hexdigest()[:16]
        conflicts.append(
            ConflictRecord(
                conflict_id=f"cfl_{cid}",
                concept_urn=concept.concept_urn,
                concept_name=concept.name,
                tier=ConceptTier.ATTRIBUTE,
                conflict_type=conflict_type,
                blast_radius=blast_radius,
                owner=owner,
                evidence_hash=ev_hash,
                member_pairs=pairs,
                definitions=definitions,
                question=question,
            )
        )

    # 1. Canonical type disagreement
    types = sorted({f.canonical_type.value for f in members})
    if len(types) > 1:
        _add(
            "TYPE_MISMATCH",
            f"Attribute concept '{concept.name}' is defined with conflicting types ({', '.join(types)}) across systems. Which canonical type governs?",
        )

    # 2. Length / precision disagreement
    lengths = sorted({f.max_length for f in members if f.max_length is not None})
    if len(lengths) > 1:
        _add(
            "LENGTH_MISMATCH",
            f"Attribute concept '{concept.name}' has conflicting max lengths ({', '.join(map(str, lengths))}). What is the authoritative length limit?",
        )
    precisions = sorted(
        {(f.numeric_precision, f.numeric_scale) for f in members if f.numeric_precision is not None}
    )
    if len(precisions) > 1:
        fmt = ", ".join(f"({p},{s})" for p, s in precisions)
        _add(
            "PRECISION_MISMATCH",
            f"Attribute concept '{concept.name}' has conflicting numeric precisions ({fmt}). Which precision/scale is authoritative?",
        )

    # 3. Code-set / enum disagreement
    enum_sets = {tuple(sorted(f.enum_values)) for f in members if f.enum_values}
    if len(enum_sets) > 1:
        _add(
            "CODESET_MISMATCH",
            f"Attribute concept '{concept.name}' defines different allowed code-set values across systems. Which value set is canonical?",
        )

    # 4. Uniqueness / key role disagreement
    unique_flags = {f.is_primary_key or f.is_unique for f in members}
    if len(unique_flags) > 1:
        _add(
            "UNIQUENESS_MISMATCH",
            f"Attribute concept '{concept.name}' is unique/key in some systems and non-unique in others. Should uniqueness be enforced?",
        )

    # 5. Nullability disagreement
    null_flags = {f.nullable for f in members}
    if len(null_flags) > 1:
        _add(
            "NULLABILITY_MISMATCH",
            f"Attribute concept '{concept.name}' is required (NOT NULL) in some systems and nullable in others. Is this attribute mandatory?",
        )

    return conflicts


def _minhash_jaccard(mh_a: list[int], mh_b: list[int]) -> float:
    if not mh_a or not mh_b or len(mh_a) != len(mh_b):
        return 0.0
    matches = sum(1 for x, y in zip(mh_a, mh_b, strict=True) if x == y)
    return round(matches / len(mh_a), 6)


def run_matching_pipeline(
    datasets: list[DatasetRecord],
    fields: list[FieldRecord],
    lineage_edges: list[LineageEdge],
    matching_config: MatchingConfig,
    *,
    decisions: list[DecisionRecord] | None = None,
    extra_abbreviations: dict[str, str] | None = None,
    embeddings: dict[str, list[float]] | None = None,
    profile_sketches: dict[str, ProfileSketchRecord] | None = None,
    scorer_weights: ScorerWeights | None = None,
    reduced_signal: bool = True,
    ai_provider: str | None = None,
    ai_model: str | None = None,
) -> MatchingResult:
    """Execute two-tier blocking, scoring, cohesion clustering, and conflict generation."""
    datasets_by_urn = {d.dataset_urn: d for d in datasets}
    fields_by_urn = {f.field_urn: f for f in fields}

    # Partition boilerplate columns (excluded from business-concept clustering)
    boilerplate_fields = [f for f in fields if f.is_boilerplate]
    business_fields = [f for f in fields if not f.is_boilerplate]

    # Decision constraints (must-link / cannot-link)
    must_link: set[tuple[str, str]] = set()
    cannot_link: set[tuple[str, str]] = set()
    for dec in decisions or []:
        if dec.reopened:
            continue
        pair = canonical_pair(dec.urn_a, dec.urn_b)
        if dec.verdict == DecisionVerdict.SAME_CONCEPT:
            must_link.add(pair)
        else:
            cannot_link.add(pair)

    # Precompute column & PK tokens per dataset for entity scoring
    ds_col_tokens: dict[str, set[str]] = defaultdict(set)
    ds_pk_tokens: dict[str, set[str]] = defaultdict(set)
    for f in business_fields:
        toks = tokenize_identifier(f.column_name, extra_abbreviations)
        ds_col_tokens[f.dataset_urn].update(toks)
        if f.is_primary_key:
            ds_pk_tokens[f.dataset_urn].update(toks)

    # ------------------------------------------------------------------
    # TIER 1: ENTITY CONCEPTS (tables / objects)
    # ------------------------------------------------------------------
    entity_blocks: dict[str, list[DatasetRecord]] = defaultdict(list)
    for ds in sorted(datasets, key=lambda d: d.dataset_urn):
        toks = tokenize_identifier(ds.table_name, extra_abbreviations)
        for tok in set(toks):
            if len(tok) >= 2:
                entity_blocks[tok].append(ds)

    seen_entity_pairs: set[tuple[str, str]] = set()
    entity_scores: list[PairScore] = []
    for block_key in sorted(entity_blocks.keys()):
        bucket = entity_blocks[block_key]
        if len(bucket) < 2 or len(bucket) > MAX_BLOCK_SIZE:
            continue
        for i in range(len(bucket)):
            for j in range(i + 1, len(bucket)):
                ds_a, ds_b = bucket[i], bucket[j]
                if ds_a.system_id == ds_b.system_id and ds_a.schema_name == ds_b.schema_name:
                    continue
                pair = canonical_pair(ds_a.dataset_urn, ds_b.dataset_urn)
                if pair in seen_entity_pairs:
                    continue
                seen_entity_pairs.add(pair)
                ps = score_entity_pair(
                    ds_a,
                    ds_b,
                    ds_col_tokens[ds_a.dataset_urn],
                    ds_col_tokens[ds_b.dataset_urn],
                    ds_pk_tokens[ds_a.dataset_urn],
                    ds_pk_tokens[ds_b.dataset_urn],
                    extra_abbreviations=extra_abbreviations,
                    reduced_signal=reduced_signal,
                    ai_provider=ai_provider,
                    ai_model=ai_model,
                )
                if ps.score >= matching_config.min_intra_cluster_cohesion * 0.7:
                    entity_scores.append(ps)

    entity_must = {(a, b) for a, b in must_link if a in datasets_by_urn and b in datasets_by_urn}
    entity_cannot = {(a, b) for a, b in cannot_link if a in datasets_by_urn and b in datasets_by_urn}

    entity_clusters = cluster_with_cohesion(
        entity_scores,
        merge_threshold=matching_config.entity_match_threshold,
        min_intra_cluster_cohesion=matching_config.min_intra_cluster_cohesion,
        must_link=entity_must,
        cannot_link=entity_cannot,
    )

    concepts: list[ConceptRecord] = []
    dataset_to_entity_urn: dict[str, str] = {}
    matched_dataset_urns: set[str] = set()

    for cl in entity_clusters:
        c_urn = urn_concept(ConceptTier.ENTITY, list(cl.members))
        member_objs = [datasets_by_urn[u] for u in cl.members if u in datasets_by_urn]
        c_name = _best_concept_name([d.table_name for d in member_objs], extra_abbreviations)
        c_members = [
            ConceptMember(
                concept_urn=c_urn,
                member_urn=d.dataset_urn,
                tier=ConceptTier.ENTITY,
                system_id=d.system_id,
                schema_name=d.schema_name,
                table_name=d.table_name,
                cohesion_score=cl.min_pairwise_score,
            )
            for d in member_objs
        ]
        concepts.append(
            ConceptRecord(
                concept_urn=c_urn,
                name=c_name,
                tier=ConceptTier.ENTITY,
                min_pairwise_score=cl.min_pairwise_score,
                avg_pairwise_score=cl.avg_pairwise_score,
                member_count=len(c_members),
                reduced_signal=reduced_signal,
                members=c_members,
            )
        )
        for d in member_objs:
            dataset_to_entity_urn[d.dataset_urn] = c_urn
            matched_dataset_urns.add(d.dataset_urn)

    # ------------------------------------------------------------------
    # TIER 2: ATTRIBUTE CONCEPTS (non-boilerplate columns & code sets)
    # ------------------------------------------------------------------
    attr_blocks: dict[tuple[str, str], list[FieldRecord]] = defaultdict(list)
    for f in sorted(business_fields, key=lambda x: x.field_urn):
        toks = tokenize_identifier(f.column_name, extra_abbreviations)
        scope_key = dataset_to_entity_urn.get(f.dataset_urn, "cross_entity")
        for tok in set(toks):
            if len(tok) >= 2:
                attr_blocks[(scope_key, tok)].append(f)
                # Also allow cross-entity attribute matching on specific multi-token business names
                if scope_key != "cross_entity" and len(toks) >= 2:
                    attr_blocks[("cross_entity", "_".join(sorted(set(toks))))].append(f)

    # Index observed join neighbors for join-graph similarity signal
    ds_join_neighbors: dict[str, set[str]] = defaultdict(set)
    for edge in lineage_edges:
        if edge.edge_type in {"OBSERVED_JOIN", "FOREIGN_KEY", "STORED_PROC_JOIN"}:
            ds_join_neighbors[edge.source_urn].add(edge.target_urn)
            ds_join_neighbors[edge.target_urn].add(edge.source_urn)

    seen_attr_pairs: set[tuple[str, str]] = set()
    attr_scores: list[PairScore] = []
    for block_key in sorted(attr_blocks.keys()):
        bucket = attr_blocks[block_key]
        if len(bucket) < 2 or len(bucket) > MAX_BLOCK_SIZE:
            continue
        for i in range(len(bucket)):
            for j in range(i + 1, len(bucket)):
                f_a, f_b = bucket[i], bucket[j]
                if f_a.dataset_urn == f_b.dataset_urn:
                    continue
                pair = canonical_pair(f_a.field_urn, f_b.field_urn)
                if pair in seen_attr_pairs:
                    continue
                seen_attr_pairs.add(pair)
                ent_a = dataset_to_entity_urn.get(f_a.dataset_urn)
                ent_b = dataset_to_entity_urn.get(f_b.dataset_urn)
                same_ent = ent_a is not None and ent_a == ent_b

                # Optional join-graph signal (direct join or shared join neighbor)
                jg_score = 0.0
                if f_b.dataset_urn in ds_join_neighbors.get(f_a.dataset_urn, set()):
                    jg_score = 1.0
                elif ds_join_neighbors.get(f_a.dataset_urn) and ds_join_neighbors.get(f_b.dataset_urn):
                    n_a = ds_join_neighbors[f_a.dataset_urn]
                    n_b = ds_join_neighbors[f_b.dataset_urn]
                    if n_a & n_b:
                        jg_score = round(len(n_a & n_b) / len(n_a | n_b), 6)

                # Optional AI job 2 embedding cosine similarity
                emb_score = 0.0
                if embeddings:
                    vec_a = embeddings.get(f_a.column_name.lower())
                    vec_b = embeddings.get(f_b.column_name.lower())
                    emb_score = cosine_similarity(vec_a, vec_b)

                # Optional Phase 4 profiling MinHash overlap (records never move)
                val_overlap = 0.0
                if profile_sketches:
                    sk_a = profile_sketches.get(f_a.field_urn)
                    sk_b = profile_sketches.get(f_b.field_urn)
                    if sk_a and sk_b:
                        val_overlap = _minhash_jaccard(sk_a.minhash, sk_b.minhash)

                ps = score_attribute_pair(
                    f_a,
                    f_b,
                    same_entity_cluster=same_ent,
                    extra_abbreviations=extra_abbreviations,
                    reduced_signal=reduced_signal,
                    ai_provider=ai_provider,
                    ai_model=ai_model,
                    join_graph_score=jg_score,
                    embedding_score=emb_score,
                    value_overlap_score=val_overlap,
                    weights=scorer_weights,
                )
                if ps.score >= matching_config.min_intra_cluster_cohesion * 0.7:
                    attr_scores.append(ps)

    attr_must = {(a, b) for a, b in must_link if a in fields_by_urn and b in fields_by_urn}
    attr_cannot = {(a, b) for a, b in cannot_link if a in fields_by_urn and b in fields_by_urn}

    attr_clusters = cluster_with_cohesion(
        attr_scores,
        merge_threshold=matching_config.attribute_match_threshold,
        min_intra_cluster_cohesion=matching_config.min_intra_cluster_cohesion,
        must_link=attr_must,
        cannot_link=attr_cannot,
    )

    matched_field_urns: set[str] = set()
    conflicts: list[ConflictRecord] = []

    for cl in attr_clusters:
        c_urn = urn_concept(ConceptTier.ATTRIBUTE, list(cl.members))
        member_fields = [fields_by_urn[u] for u in cl.members if u in fields_by_urn]
        c_name = _best_concept_name([f.column_name for f in member_fields], extra_abbreviations)
        parent_ents = {
            dataset_to_entity_urn[f.dataset_urn]
            for f in member_fields
            if f.dataset_urn in dataset_to_entity_urn
        }
        parent_entity_urn = next(iter(parent_ents)) if len(parent_ents) == 1 else None
        c_members = [
            ConceptMember(
                concept_urn=c_urn,
                member_urn=f.field_urn,
                tier=ConceptTier.ATTRIBUTE,
                system_id=f.system_id,
                schema_name=f.schema_name,
                table_name=f.table_name,
                column_name=f.column_name,
                canonical_type=f.canonical_type.value,
                cohesion_score=cl.min_pairwise_score,
                is_boilerplate=f.is_boilerplate,
            )
            for f in member_fields
        ]
        concept = ConceptRecord(
            concept_urn=c_urn,
            name=c_name,
            tier=ConceptTier.ATTRIBUTE,
            parent_entity_urn=parent_entity_urn,
            min_pairwise_score=cl.min_pairwise_score,
            avg_pairwise_score=cl.avg_pairwise_score,
            member_count=len(c_members),
            reduced_signal=reduced_signal,
            members=c_members,
        )
        concepts.append(concept)
        for f in member_fields:
            matched_field_urns.add(f.field_urn)

        conflicts.extend(
            _generate_conflicts_for_attribute_concept(
                concept, fields_by_urn, datasets_by_urn, lineage_edges
            )
        )

    # Check if any prior decision's evidence hash moved on this rescan
    conflict_ev_by_pair: dict[tuple[str, str], set[str]] = defaultdict(set)
    for cfl in conflicts:
        for p in cfl.member_pairs:
            conflict_ev_by_pair[canonical_pair(p[0], p[1])].add(cfl.evidence_hash)

    reopened_ids: list[str] = []
    for dec in decisions or []:
        pair = canonical_pair(dec.urn_a, dec.urn_b)
        current_hashes = conflict_ev_by_pair.get(pair)
        if current_hashes and dec.evidence_hash not in current_hashes:
            reopened_ids.append(dec.decision_id)

    # Sort deterministically: conflicts by blast radius desc, then conflict_id
    conflicts.sort(key=lambda c: (-c.blast_radius, c.conflict_id))
    concepts.sort(key=lambda c: (c.tier.value, c.concept_urn))

    orphan_datasets = sorted(
        [d for d in datasets if d.dataset_urn not in matched_dataset_urns],
        key=lambda d: d.dataset_urn,
    )
    orphan_fields = sorted(
        [f for f in business_fields if f.field_urn not in matched_field_urns],
        key=lambda f: f.field_urn,
    )

    return MatchingResult(
        pair_scores=entity_scores + attr_scores,
        concepts=concepts,
        conflicts=conflicts,
        orphan_datasets=orphan_datasets,
        orphan_fields=orphan_fields,
        boilerplate_fields=sorted(boilerplate_fields, key=lambda f: f.field_urn),
        reopened_decision_ids=reopened_ids,
    )
