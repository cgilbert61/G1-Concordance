"""Explicit, logged per-estate scorer weight retraining from human Decision Records.

Retraining is a deliberate, logged operation — never silent. Uses deterministic
regularized updates anchored to labeled (URN_A, URN_B) -> SAME_CONCEPT / DIFFERENT_CONCEPT
decisions and reports precision and recall separately.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from g1_concordance.activity import ActivityLogger
from g1_concordance.models import DecisionVerdict, ScorerWeights, canonical_pair
from g1_concordance.storage.duckdb_store import DuckDBGraphStore

_SIGNAL_FIELDS = (
    ("name_weight", "name_score"),
    ("type_weight", "type_score"),
    ("key_weight", "key_score"),
    ("context_weight", "context_score"),
    ("join_weight", "join_graph_score"),
    ("embedding_weight", "embedding_score"),
    ("value_overlap_weight", "value_overlap_score"),
)


@dataclass(frozen=True)
class RetrainReport:
    version: int
    actor: str
    sample_count: int
    previous_weights: dict[str, float]
    new_weights: dict[str, float]
    training_precision: float
    training_recall: float


def retrain_estate_scorer(
    store: DuckDBGraphStore,
    activity: ActivityLogger,
    project_id: str,
    *,
    actor: str,
    threshold: float = 0.78,
    learning_rate: float = 0.08,
    epochs: int = 25,
) -> RetrainReport:
    """Deliberately retrain per-estate scoring weights from labeled human decisions."""
    clean_actor = actor.strip()
    if not clean_actor:
        raise ValueError("Scorer retraining requires a named human actor.")

    decisions = [d for d in store.list_decisions() if not d.reopened]
    if not decisions:
        raise ValueError("No labeled decisions available to retrain scorer weights.")

    # Load latest evidence vectors per canonical pair from pair_scores
    rows = store.conn.execute(
        "SELECT urn_a, urn_b, evidence_json FROM pair_scores ORDER BY run_id DESC"
    ).fetchall()
    ev_by_pair: dict[tuple[str, str], dict[str, float]] = {}
    for u_a, u_b, ev_json in rows:
        pair = canonical_pair(str(u_a), str(u_b))
        if pair not in ev_by_pair:
            ev_by_pair[pair] = json.loads(ev_json)

    examples: list[tuple[dict[str, float], int]] = []
    for dec in decisions:
        pair = canonical_pair(dec.urn_a, dec.urn_b)
        if pair in ev_by_pair:
            label = 1 if dec.verdict == DecisionVerdict.SAME_CONCEPT else 0
            examples.append((ev_by_pair[pair], label))

    if not examples:
        raise ValueError(
            "None of the recorded decisions have matching pair_scores evidence in the graph store."
        )

    latest = store.get_latest_scorer_weights(project_id)
    prev_w = ScorerWeights(**latest["weights"]) if latest else ScorerWeights()
    prev_dict = prev_w.model_dump()
    w = dict(prev_dict)

    # Deterministic regularized perceptron/L2 update bounded to non-negative weights
    for _ in range(epochs):
        for ev, label in examples:
            num = sum(w[wk] * float(ev.get(sk, 0.0)) for wk, sk in _SIGNAL_FIELDS)
            den = sum(w[wk] for wk, sk in _SIGNAL_FIELDS if float(ev.get(sk, 0.0)) > 0 or wk in {"name_weight", "type_weight", "key_weight", "context_weight"})
            pred = num / den if den > 0 else 0.0
            err = float(label) - pred
            for wk, sk in _SIGNAL_FIELDS:
                x = float(ev.get(sk, 0.0))
                if x > 0.0:
                    # Slight L2 pull toward conservative defaults to prevent overfitting
                    w[wk] = max(0.0, w[wk] + learning_rate * (err * x - 0.02 * (w[wk] - prev_dict[wk])))

    # Normalize core weights to sum cleanly while preserving conservative name floor
    w["name_weight"] = max(0.40, w["name_weight"])
    total_w = sum(w.values()) or 1.0
    w = {k: round(v / total_w, 4) for k, v in w.items()}

    # Evaluate separate precision and recall on training examples
    tp = fp = fn = 0
    for ev, label in examples:
        num = sum(w[wk] * float(ev.get(sk, 0.0)) for wk, sk in _SIGNAL_FIELDS)
        den = sum(w[wk] for wk, sk in _SIGNAL_FIELDS if float(ev.get(sk, 0.0)) > 0 or wk in {"name_weight", "type_weight", "key_weight", "context_weight"})
        score = num / den if den > 0 else 0.0
        pred_pos = score >= threshold
        if pred_pos and label == 1:
            tp += 1
        elif pred_pos and label == 0:
            fp += 1
        elif not pred_pos and label == 1:
            fn += 1

    precision = round(tp / (tp + fp), 4) if (tp + fp) else 1.0
    recall = round(tp / (tp + fn), 4) if (tp + fn) else 1.0

    ver = store.save_scorer_weights(
        project_id,
        w,
        actor=clean_actor,
        sample_count=len(examples),
        precision_val=precision,
        recall_val=recall,
    )
    activity.record(
        "scorer_retrained",
        clean_actor,
        {
            "version": ver,
            "sample_count": len(examples),
            "precision": precision,
            "recall": recall,
            "previous_weights": prev_dict,
            "new_weights": w,
        },
    )
    return RetrainReport(
        version=ver,
        actor=clean_actor,
        sample_count=len(examples),
        previous_weights=prev_dict,
        new_weights=w,
        training_precision=precision,
        training_recall=recall,
    )
