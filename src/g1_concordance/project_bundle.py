"""Portable project export & import (graph snapshot, decisions, config — NEVER credentials)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from g1_concordance.models import (
    ActivityLogEntry,
    BehaviorEvidenceWindow,
    CodeSetRecord,
    ConceptRecord,
    ConflictRecord,
    ConstraintRecord,
    DatasetRecord,
    DecisionRecord,
    EstateConfig,
    FieldRecord,
    LineageEdge,
    ProfileSketchRecord,
    RunProvenance,
    RunStatus,
    SystemCoverageEntry,
    utc_now_iso,
)
from g1_concordance.sdk import Concordance, Project


def export_project_bundle(project: Project, bundle_path: Path, *, actor: str) -> Path:
    """Export project graph snapshot, decisions, activity log, and config (NEVER credentials/private keys)."""
    cfg = project.load_config()
    runs = project.graph.list_runs()
    latest_run = runs[0] if runs else None

    snapshot: dict[str, Any] = {}
    if latest_run:
        rid = latest_run["run_id"]
        snapshot = {
            "run": latest_run,
            "datasets": [d.model_dump(mode="json") for d in project.store.get_datasets(rid)],
            "fields": [f.model_dump(mode="json") for f in project.store.get_fields(rid)],
            "constraints": [c.model_dump(mode="json") for c in project.store.get_constraints(rid)],
            "codesets": [cs.model_dump(mode="json") for cs in project.store.get_codesets(rid)],
            "lineage_edges": [e.model_dump(mode="json") for e in project.store.get_lineage_edges(rid)],
            "concepts": [c.model_dump(mode="json") for c in project.store.get_concepts(rid)],
            "conflicts": [c.model_dump(mode="json") for c in project.store.get_conflicts(rid)],
            "coverage": [c.model_dump(mode="json") for c in project.store.get_coverage_entries(rid)],
            "behavior_windows": [w.model_dump(mode="json") for w in project.store.get_behavior_windows(rid)],
            "profile_sketches": [s.model_dump(mode="json") for s in project.store.get_profile_sketches(rid)],
        }

    bundle = {
        "schema_version": "1.0.0",
        "bundle_type": "g1_concordance_project",
        "exported_at": utc_now_iso(),
        "exported_by": actor,
        "project_id": project.project_id,
        "config": cfg.model_dump(mode="json") if cfg else None,
        "signing_public_keys": project.store.list_signing_keys(),  # public keys ONLY, never private
        "decisions": [d.model_dump(mode="json") for d in project.store.list_decisions()],
        "activity_log": [a.model_dump(mode="json") for a in project.store.list_activity(project.project_id)],
        "latest_weights": project.store.get_latest_scorer_weights(project.project_id),
        "snapshot": snapshot,
    }
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    bundle_path.write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
    project.activity.record(
        "project_exported", actor, {"bundle_path": str(bundle_path), "includes_credentials": False}
    )
    return bundle_path


def import_project_bundle(
    concordance: Concordance,
    bundle_path: Path,
    *,
    actor: str,
    target_project_id: str | None = None,
) -> Project:
    """Import a portable project bundle intact into a fresh install (no credentials imported)."""
    raw = json.loads(bundle_path.read_text(encoding="utf-8"))
    if raw.get("bundle_type") != "g1_concordance_project":
        raise ValueError("Invalid G1 Concordance project bundle")

    pid = target_project_id or str(raw["project_id"])
    proj = concordance.open_project(pid)

    if raw.get("config"):
        cfg = EstateConfig.model_validate(raw["config"])
        proj.save_config(cfg, actor=actor)

    for dec in raw.get("decisions", []):
        proj.store.save_decision(DecisionRecord.model_validate(dec))

    for key in raw.get("signing_public_keys", []):
        proj.store.record_signing_key(
            key["fingerprint"], key["public_key_pem"], is_active=False
        )

    for act in raw.get("activity_log", []):
        entry = ActivityLogEntry.model_validate({**act, "project_id": pid})
        try:
            proj.store.append_activity(entry)
        except Exception:
            pass

    if raw.get("latest_weights"):
        lw = raw["latest_weights"]
        proj.store.save_scorer_weights(
            pid,
            lw["weights"],
            actor=lw.get("actor", actor),
            sample_count=int(lw.get("sample_count", 0)),
            precision_val=lw.get("precision_val"),
            recall_val=lw.get("recall_val"),
        )

    snap = raw.get("snapshot") or {}
    if snap.get("run"):
        r = snap["run"]
        rid = str(r["run_id"])
        prov = RunProvenance(
            run_id=rid,
            scanner_version=str(r["scanner_version"]),
            config_hash=str(r["config_hash"]),
            estate_snapshot_id=str(r["estate_snapshot_id"]),
            ai_enabled=bool(r.get("ai_enabled", False)),
            ai_provider=r.get("ai_provider"),
            ai_model=r.get("ai_model"),
            ai_version=r.get("ai_version"),
        )
        proj.store.create_run(pid, prov)
        proj.store.insert_datasets(rid, [DatasetRecord.model_validate(x) for x in snap.get("datasets", [])])
        proj.store.insert_fields(rid, [FieldRecord.model_validate(x) for x in snap.get("fields", [])])
        proj.store.insert_constraints(rid, [ConstraintRecord.model_validate(x) for x in snap.get("constraints", [])])
        proj.store.insert_codesets(rid, [CodeSetRecord.model_validate(x) for x in snap.get("codesets", [])])
        proj.store.insert_lineage_edges(rid, [LineageEdge.model_validate(x) for x in snap.get("lineage_edges", [])])
        proj.store.insert_concepts(rid, [ConceptRecord.model_validate(x) for x in snap.get("concepts", [])])
        proj.store.insert_conflicts(rid, [ConflictRecord.model_validate(x) for x in snap.get("conflicts", [])])
        proj.store.save_coverage_entries(rid, [SystemCoverageEntry.model_validate(x) for x in snap.get("coverage", [])])
        proj.store.save_behavior_windows(rid, [BehaviorEvidenceWindow.model_validate(x) for x in snap.get("behavior_windows", [])])
        proj.store.save_profile_sketches(rid, [ProfileSketchRecord.model_validate(x) for x in snap.get("profile_sketches", [])])
        proj.store.update_run_status(rid, RunStatus(str(r.get("status", "completed"))), str(r.get("stage", "completed")))

    proj.activity.record(
        "project_imported",
        actor,
        {"source_project_id": raw.get("project_id"), "bundle_path": str(bundle_path)},
    )
    return proj
