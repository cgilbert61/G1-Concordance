"""Cohesion-enforced clustering (strictly forbidding naive connected components).

Every emitted cluster enforces a minimum intra-cluster pairwise score floor
(complete-linkage discipline) so transitive chaining (A~B, B~C, A!~C) cannot
produce false merges. Pairwise decisions act as must-link / cannot-link constraints.
"""

from __future__ import annotations

from dataclasses import dataclass

from g1_concordance.models import PairScore, canonical_pair


@dataclass(frozen=True)
class CohesiveCluster:
    members: tuple[str, ...]
    min_pairwise_score: float
    avg_pairwise_score: float


def cluster_with_cohesion(
    pair_scores: list[PairScore],
    *,
    merge_threshold: float,
    min_intra_cluster_cohesion: float,
    must_link: set[tuple[str, str]] | None = None,
    cannot_link: set[tuple[str, str]] | None = None,
) -> list[CohesiveCluster]:
    """Build deterministic cohesive clusters using complete-linkage discipline."""
    must_set = {canonical_pair(a, b) for a, b in (must_link or set())}
    cannot_set = {canonical_pair(a, b) for a, b in (cannot_link or set())}

    score_lookup: dict[tuple[str, str], float] = {}
    nodes: set[str] = set()
    for ps in pair_scores:
        key = canonical_pair(ps.urn_a, ps.urn_b)
        prev = score_lookup.get(key)
        if prev is None or ps.score > prev:
            score_lookup[key] = ps.score
        if ps.score >= merge_threshold:
            nodes.add(key[0])
            nodes.add(key[1])
    for a, b in must_set:
        if (a, b) not in cannot_set:
            nodes.add(a)
            nodes.add(b)

    if not nodes:
        return []

    # Map each node -> cluster id; cluster id -> sorted set of members
    sorted_nodes = sorted(nodes)
    node_to_cid: dict[str, int] = {n: idx for idx, n in enumerate(sorted_nodes)}
    clusters: dict[int, list[str]] = {idx: [n] for idx, n in enumerate(sorted_nodes)}

    def _can_merge(cid_a: int, cid_b: int, *, force_must_link: bool = False) -> bool:
        members_a = clusters[cid_a]
        members_b = clusters[cid_b]
        for u in members_a:
            for v in members_b:
                pair = canonical_pair(u, v)
                if pair in cannot_set:
                    return False
                if force_must_link or pair in must_set:
                    continue
                pair_score = score_lookup.get(pair, 0.0)
                if pair_score < min_intra_cluster_cohesion:
                    return False
        return True

    def _merge(cid_a: int, cid_b: int) -> None:
        keep, drop = (cid_a, cid_b) if cid_a < cid_b else (cid_b, cid_a)
        for member in clusters[drop]:
            node_to_cid[member] = keep
        clusters[keep].extend(clusters[drop])
        clusters[keep].sort()
        del clusters[drop]

    # 1. Apply human-decided must-link constraints first (unless blocked by cannot-link)
    for a, b in sorted(must_set):
        if a in node_to_cid and b in node_to_cid:
            ca, cb = node_to_cid[a], node_to_cid[b]
            if ca != cb and _can_merge(ca, cb, force_must_link=True):
                _merge(ca, cb)

    # 2. Greedily merge highest-scoring candidate pairs subject to full intra-cluster cohesion
    candidates = [
        (ps.score, *canonical_pair(ps.urn_a, ps.urn_b))
        for ps in pair_scores
        if ps.score >= merge_threshold
    ]
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))

    for _score, u, v in candidates:
        ca, cb = node_to_cid[u], node_to_cid[v]
        if ca == cb:
            continue
        if _can_merge(ca, cb):
            _merge(ca, cb)

    # 3. Emit multi-member clusters with verified cohesion statistics
    emitted: list[CohesiveCluster] = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        pair_vals: list[float] = []
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                pair = canonical_pair(members[i], members[j])
                if pair in must_set and pair not in score_lookup:
                    pair_vals.append(1.0)
                else:
                    pair_vals.append(score_lookup.get(pair, 0.0))
        emitted.append(
            CohesiveCluster(
                members=tuple(members),
                min_pairwise_score=round(min(pair_vals), 6),
                avg_pairwise_score=round(sum(pair_vals) / len(pair_vals), 6),
            )
        )

    emitted.sort(key=lambda c: c.members)
    return emitted
