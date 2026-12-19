"""Matching, cohesion-enforced clustering, and conflict generation package."""

from g1_concordance.matching.clustering import CohesiveCluster, cluster_with_cohesion
from g1_concordance.matching.engine import MatchingResult, run_matching_pipeline
from g1_concordance.matching.scorer import (
    jaro_winkler,
    name_similarity,
    score_attribute_pair,
    score_entity_pair,
    type_compatibility,
)

__all__ = [
    "CohesiveCluster",
    "MatchingResult",
    "cluster_with_cohesion",
    "jaro_winkler",
    "name_similarity",
    "run_matching_pipeline",
    "score_attribute_pair",
    "score_entity_pair",
    "type_compatibility",
]
