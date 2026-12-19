"""Behavior layer: SQL query-history and ETL definition join-edge extraction.

Parses real SQL query history and ETL scripts into weighted OBSERVED_JOIN edges
and records the exact retention window per system so join weights are comparable.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from g1_concordance.models import (
    BehaviorEvidenceWindow,
    LineageEdge,
    canonical_pair,
    urn_dataset,
    urn_lineage,
)

# Match FROM / JOIN table [AS] alias
_TABLE_REF_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+([a-zA-Z_][\w$]*(?:\.[a-zA-Z_][\w$]*)?)(?:\s+(?:AS\s+)?([a-zA-Z_][\w$]*))?",
    re.IGNORECASE,
)
# Match join predicates: alias1.col1 = alias2.col2
_JOIN_PRED_RE = re.compile(
    r"\b([a-zA-Z_][\w$]*)\.([a-zA-Z_][\w$]*)\s*=\s*([a-zA-Z_][\w$]*)\.([a-zA-Z_][\w$]*)\b"
)
_SQL_KEYWORDS = {
    "on",
    "where",
    "inner",
    "left",
    "right",
    "full",
    "outer",
    "cross",
    "join",
    "group",
    "order",
    "having",
    "limit",
    "union",
    "set",
    "and",
    "or",
}


def extract_joins_from_sql(
    sql: str,
    *,
    system_id: str,
    default_schema: str = "public",
) -> list[tuple[str, str, str, str]]:
    """Extract (dataset_urn_a, col_a, dataset_urn_b, col_b) join pairs from a SQL statement."""
    alias_map: dict[str, tuple[str, str]] = {}
    for raw_tbl, alias in _TABLE_REF_RE.findall(sql):
        if "." in raw_tbl:
            sch, tbl = raw_tbl.split(".", 1)
        else:
            sch, tbl = default_schema, raw_tbl
        sch_l, tbl_l = sch.lower(), tbl.lower()
        alias_map[tbl_l] = (sch_l, tbl_l)
        if alias and alias.lower() not in _SQL_KEYWORDS:
            alias_map[alias.lower()] = (sch_l, tbl_l)

    joins: list[tuple[str, str, str, str]] = []
    for left_ref, left_col, right_ref, right_col in _JOIN_PRED_RE.findall(sql):
        lr, rr = left_ref.lower(), right_ref.lower()
        if lr not in alias_map or rr not in alias_map:
            continue
        sch_a, tbl_a = alias_map[lr]
        sch_b, tbl_b = alias_map[rr]
        if (sch_a, tbl_a) == (sch_b, tbl_b):
            continue
        urn_a = urn_dataset(system_id, sch_a, tbl_a)
        urn_b = urn_dataset(system_id, sch_b, tbl_b)
        joins.append((urn_a, left_col.lower(), urn_b, right_col.lower()))
    return joins


def parse_query_history_file(
    history_path: Path,
    *,
    system_id: str,
    default_schema: str = "public",
    source_kind: str = "query_history",
) -> tuple[list[LineageEdge], BehaviorEvidenceWindow]:
    """Parse a JSON or SQL query-history / ETL file into weighted edges + retention window.

    JSON format:
    {
      "window_start": "2026-11-19T00:00:00Z",
      "window_end": "2026-12-19T00:00:00Z",
      "queries": [{"sql": "SELECT ...", "calls": 120, "is_report": false}]
    }
    Plain .sql files are also supported (split on ';', calls=1 each).
    """
    text = history_path.read_text(encoding="utf-8")
    window_start: str | None = None
    window_end: str | None = None
    retention_days = 0.0
    queries: list[dict[str, Any]] = []

    if history_path.suffix.lower() == ".json":
        raw = json.loads(text)
        window_start = raw.get("window_start")
        window_end = raw.get("window_end")
        if raw.get("retention_days") is not None:
            retention_days = float(raw["retention_days"])
        elif window_start and window_end:
            try:
                dt_s = datetime.fromisoformat(window_start.replace("Z", "+00:00"))
                dt_e = datetime.fromisoformat(window_end.replace("Z", "+00:00"))
                retention_days = round(max(0.0, (dt_e - dt_s).total_seconds() / 86400.0), 2)
            except ValueError:
                retention_days = 0.0
        queries = list(raw.get("queries", []))
    else:
        for stmt in text.split(";"):
            if stmt.strip():
                queries.append({"sql": stmt, "calls": 1, "is_report": False})

    edge_weights: dict[tuple[str, str], float] = defaultdict(float)
    edge_cols: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    report_hits: dict[tuple[str, str], int] = defaultdict(int)

    for q in queries:
        sql = str(q.get("sql", ""))
        calls = float(q.get("calls", 1))
        is_report = bool(q.get("is_report", False))
        for u_a, col_a, u_b, col_b in extract_joins_from_sql(
            sql, system_id=system_id, default_schema=default_schema
        ):
            pair = canonical_pair(u_a, u_b)
            # Re-weight reports higher so blast radius reflects reporting impact
            eff_weight = calls * (2.0 if is_report else 1.0)
            edge_weights[pair] += eff_weight
            edge_cols[pair].add((col_a, col_b))
            if is_report:
                report_hits[pair] += 1

    edges: list[LineageEdge] = []
    for (u_a, u_b), weight in sorted(edge_weights.items()):
        edges.append(
            LineageEdge(
                edge_urn=urn_lineage(u_a, u_b) + ":observed_join",
                source_urn=u_a,
                target_urn=u_b,
                edge_type="OBSERVED_JOIN",
                weight=round(weight, 4),
                metadata={
                    "join_columns": sorted(f"{c1}={c2}" for c1, c2 in edge_cols[(u_a, u_b)]),
                    "report_queries": report_hits[(u_a, u_b)],
                    "retention_days": retention_days,
                },
            )
        )

    window = BehaviorEvidenceWindow(
        system_id=system_id,
        window_start=window_start,
        window_end=window_end,
        retention_days=retention_days,
        query_count=len(queries),
        source_kind=source_kind,
    )
    return edges, window
