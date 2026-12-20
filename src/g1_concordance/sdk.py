"""Public Python SDK and end-to-end Phase 1 reconciliation pipeline orchestrator."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Ensure built-in dialect packs register on SDK import
import g1_concordance.extraction  # noqa: F401
from g1_concordance.activity import ActivityLogger
from g1_concordance.ai import (
    AIController,
    AIProviderAdapter,
    CostEstimate,
    GeminiProviderAdapter,
    has_valid_terms_acknowledgement,
)
from g1_concordance.behavior import parse_query_history_file
from g1_concordance.config import compute_config_hash, load_estate_config, save_estate_config
from g1_concordance.decisions import DecisionManager
from g1_concordance.discovery import discover_from_estate_config
from g1_concordance.matching import run_matching_pipeline
from g1_concordance.matching.retrain import RetrainReport, retrain_estate_scorer
from g1_concordance.models import (
    BehaviorEvidenceWindow,
    ConceptRecord,
    ConflictRecord,
    CoverageState,
    CoverageStatementPayload,
    DatasetRecord,
    DecisionRecord,
    EstateConfig,
    FieldRecord,
    LineageEdge,
    ProfileSketchRecord,
    RunProvenance,
    RunStatus,
    ScorerWeights,
    SignedCoverageStatement,
    SystemCoverageEntry,
    urn_dataset,
    urn_lineage,
)
from g1_concordance.normalization import classify_fields_boilerplate, tokenize_identifier
from g1_concordance.outputs import (
    DEFAULT_RENDERERS,
    BuildPackExportResult,
    BuildPackRenderer,
    build_cross_reference_doc,
    build_decision_queue_doc,
    build_single_occurrence_doc,
    export_ontology_build_pack,
    render_coverage_statement_pdf,
    render_dossier_html,
    render_dossier_pdf,
    write_cross_reference_files,
    write_decision_queue_files,
    write_signed_coverage_statement,
    write_single_occurrence_files,
)
from g1_concordance.plugins import get_dialect
from g1_concordance.profiling import compute_synthetic_profile_sketches
from g1_concordance.sanitization import MetadataSanitizer
from g1_concordance.search import search_estate
from g1_concordance.security import (
    LocalSecretsStore,
    SigningKeyPair,
    VerificationResult,
    load_or_create_project_keypair,
    rotate_project_keypair,
    sign_coverage_statement,
    verify_coverage_statement_dict,
)
from g1_concordance.storage import DuckDBGraphStore

SCANNER_VERSION = "0.1.0"
ProgressCallback = Callable[[str, str, int], None]
_SAFE_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")


def _safe_child_path(base_dir: Path, *segments: str) -> Path:
    """Join untrusted path segments under base_dir with strict traversal prevention."""
    base_real = os.path.realpath(str(base_dir))
    for seg in segments:
        if not seg or not _SAFE_SEGMENT_RE.match(seg) or ".." in seg:
            raise ValueError(f"Invalid path segment: {seg!r}")
    fullpath = os.path.normpath(os.path.join(base_real, *segments))
    if not fullpath.startswith(base_real + os.sep):
        raise ValueError(f"Path traversal blocked outside {base_real}")
    return Path(fullpath)


@dataclass
class ScanResult:
    run_id: str
    status: RunStatus
    provenance: RunProvenance
    coverage: SignedCoverageStatement
    concepts: list[ConceptRecord] = field(default_factory=list)
    conflicts: list[ConflictRecord] = field(default_factory=list)
    orphan_datasets: list[DatasetRecord] = field(default_factory=list)
    orphan_fields: list[FieldRecord] = field(default_factory=list)
    boilerplate_fields: list[FieldRecord] = field(default_factory=list)
    single_occurrence_findings: list[dict[str, Any]] = field(default_factory=list)
    reopened_decision_ids: list[str] = field(default_factory=list)
    artifacts: dict[str, Path] = field(default_factory=dict)


class GraphReader:
    """Typed read-only SDK facade over a project's embedded GraphStore."""

    def __init__(self, store: DuckDBGraphStore, project_id: str) -> None:
        self._store = store
        self.project_id = project_id

    def list_runs(self) -> list[dict[str, Any]]:
        return self._store.list_runs(self.project_id)

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        return self._store.get_run(run_id)

    def get_datasets(self, run_id: str) -> list[DatasetRecord]:
        return self._store.get_datasets(run_id)

    def get_fields(self, run_id: str) -> list[FieldRecord]:
        return self._store.get_fields(run_id)

    def get_concepts(self, run_id: str) -> list[ConceptRecord]:
        return self._store.get_concepts(run_id)

    def get_conflicts(self, run_id: str) -> list[ConflictRecord]:
        return self._store.get_conflicts(run_id)

    def get_coverage(self, run_id: str) -> list[SystemCoverageEntry]:
        return self._store.get_coverage_entries(run_id)

    def list_decisions(self) -> list[DecisionRecord]:
        return self._store.list_decisions()

    def list_activity(self) -> list[Any]:
        return self._store.list_activity(self.project_id)

    def list_ai_audit(self, run_id: str | None = None) -> list[Any]:
        return self._store.list_ai_audit(run_id)

    def search(self, query: str, *, run_id: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        """Estate-wide search across datasets, fields, concepts, and code sets."""
        rid = run_id
        if not rid:
            runs = self.list_runs()
            if not runs:
                return []
            rid = runs[0]["run_id"]
        return search_estate(self._store, rid, query, kind=kind)

    def diff_runs(self, prev_run_id: str, curr_run_id: str) -> dict[str, Any]:
        """Compute structural diff between two runs."""
        prev_concepts = {c.concept_urn for c in self._store.get_concepts(prev_run_id)}
        curr_concepts = {c.concept_urn for c in self._store.get_concepts(curr_run_id)}
        prev_conflicts = {c.conflict_id for c in self._store.get_conflicts(prev_run_id)}
        curr_conflicts = {c.conflict_id for c in self._store.get_conflicts(curr_run_id)}
        return {
            "prev_run_id": prev_run_id,
            "curr_run_id": curr_run_id,
            "concepts_added": sorted(curr_concepts - prev_concepts),
            "concepts_removed": sorted(prev_concepts - curr_concepts),
            "conflicts_added": sorted(curr_conflicts - prev_conflicts),
            "conflicts_resolved": sorted(prev_conflicts - curr_conflicts),
        }


class Project:
    """Isolated G1 Concordance estate project (graph, signing key, config, secrets, logs)."""

    def __init__(self, project_id: str, project_dir: Path) -> None:
        self.project_id = project_id
        self.project_dir = project_dir
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.project_dir / "estate.yaml"
        self.runs_dir = self.project_dir / "runs"
        self.keys_dir = self.project_dir / "keys"
        self.store = DuckDBGraphStore(self.project_dir / "graph.duckdb")
        self.secrets = LocalSecretsStore(self.project_dir / "secrets.enc")
        self.activity = ActivityLogger(self.store, project_id)
        self.keypair: SigningKeyPair = load_or_create_project_keypair(self.keys_dir)
        self.store.record_signing_key(
            self.keypair.fingerprint, self.keypair.public_key_pem, is_active=True
        )
        self.decisions = DecisionManager(self.store, self.activity)
        self.graph = GraphReader(self.store, project_id)

    def retrain_scorer(self, *, actor: str) -> RetrainReport:
        """Deliberate, logged per-estate scorer retraining from attributed human decisions."""
        return retrain_estate_scorer(self.store, self.activity, self.project_id, actor=actor)

    def close(self) -> None:
        self.store.close()

    def load_config(self) -> EstateConfig | None:
        if not self.config_path.exists():
            return None
        return load_estate_config(self.config_path)

    def save_config(self, config: EstateConfig, *, actor: str) -> None:
        save_estate_config(config, self.config_path)
        self.store.ensure_project(
            self.project_id, config.project_name, config.environment_class.value
        )
        self.activity.record(
            "config_updated",
            actor,
            {
                "project_name": config.project_name,
                "environment_class": config.environment_class.value,
                "system_count": len(config.systems),
                "ai_enabled": config.ai.enabled,
            },
        )

    def rotate_signing_key(self, *, actor: str) -> tuple[SigningKeyPair, str | None]:
        new_kp, old_fp = rotate_project_keypair(self.keys_dir)
        self.keypair = new_kp
        self.store.record_signing_key(new_kp.fingerprint, new_kp.public_key_pem, is_active=True)
        self.activity.record(
            "signing_key_rotated",
            actor,
            {
                "old_fingerprint": old_fp,
                "new_fingerprint": new_kp.fingerprint,
                "new_mldsa65_fingerprint": new_kp.mldsa65_fingerprint,
            },
        )
        return new_kp, old_fp

    def estimate_ai_cost(self, config: EstateConfig | None = None) -> CostEstimate:
        """Estimate AI scan cost before starting a scan (using prior run metadata or system count)."""
        cfg = config or self.load_config()
        if cfg is None:
            raise ValueError(
                f"No estate configuration provided or saved for project '{self.project_id}'."
            )
        runs = self.graph.list_runs()
        if runs:
            rid = runs[0]["run_id"]
            datasets = self.store.get_datasets(rid)
            fields = self.store.get_fields(rid)
            concepts = self.store.get_concepts(rid)
            conflicts = self.store.get_conflicts(rid)
            vocab_tokens: set[str] = set()
            for ds in datasets:
                vocab_tokens.update(tokenize_identifier(ds.table_name))
            for fld in fields:
                if not fld.is_boilerplate:
                    vocab_tokens.update(tokenize_identifier(fld.column_name))
            unique_tokens = max(len(vocab_tokens), 1)
            concept_count = len(concepts)
            conflict_count = len(conflicts)
        else:
            sys_n = max(len(cfg.systems), 1)
            unique_tokens = sys_n * 80
            concept_count = sys_n * 25
            conflict_count = sys_n * 10
        ctrl = AIController(store=self.store, ai_config=cfg.ai, adapter=None)
        return ctrl.estimate_scan_cost(
            unique_tokens=unique_tokens,
            concept_count=concept_count,
            conflict_count=conflict_count,
        )

    def run_scan(
        self,
        config: EstateConfig | None = None,
        *,
        no_ai: bool = False,
        incremental: bool = False,
        ai_adapter: AIProviderAdapter | None = None,
        output_dir: Path | None = None,
        run_id: str | None = None,
        cancel_event: threading.Event | None = None,
        progress_cb: ProgressCallback | None = None,
    ) -> ScanResult:
        """Execute the full Phase 1 pipeline end-to-end."""
        cfg = config or self.load_config()
        if cfg is None:
            raise ValueError(
                f"No estate configuration provided or saved for project '{self.project_id}'."
            )

        self.store.ensure_project(self.project_id, cfg.project_name, cfg.environment_class.value)
        rid = run_id or f"run_{uuid.uuid4().hex[:12]}"
        cfg_hash = compute_config_hash(cfg)
        snapshot_id = hashlib.sha256(f"{self.project_id}:{cfg_hash}".encode()).hexdigest()[:16]

        ai_enabled = bool(cfg.ai.enabled and not no_ai)
        adapter: AIProviderAdapter | None = ai_adapter
        if ai_enabled and adapter is None:
            if (cfg.ai.provider or "").lower() == "gemini":
                api_key = self.secrets.resolve("store:gemini_api_key") if self.secrets.is_unlocked else None
                adapter = GeminiProviderAdapter(
                    model=cfg.ai.model or "gemini-2.5-flash",
                    api_key=api_key,
                    http_proxy=cfg.ai.http_proxy,
                )
        if not ai_enabled:
            adapter = None
        elif adapter is not None and not has_valid_terms_acknowledgement(cfg.ai, adapter.provider_name):
            # A2: Never run AI without an explicit recorded provider-terms acknowledgement
            self.activity.record(
                "ai_blocked_unacknowledged_terms",
                "system",
                {
                    "run_id": rid,
                    "provider": adapter.provider_name,
                    "model": adapter.model,
                    "reason": "Provider terms not explicitly acknowledged; falling back to No-AI mode.",
                },
            )
            adapter = None
            ai_enabled = False

        provenance = RunProvenance(
            run_id=rid,
            scanner_version=SCANNER_VERSION,
            config_hash=cfg_hash,
            estate_snapshot_id=snapshot_id,
            ai_enabled=bool(adapter is not None),
            ai_provider=adapter.provider_name if adapter else None,
            ai_model=adapter.model if adapter else None,
            ai_version=adapter.adapter_version if adapter else None,
        )
        self.store.create_run(self.project_id, provenance)
        ai_ctrl = AIController(store=self.store, ai_config=cfg.ai, adapter=adapter)
        sanitizer = MetadataSanitizer()

        def _notify(stage: str, msg: str, pct: int) -> None:
            self.store.update_run_status(rid, RunStatus.RUNNING, stage)
            if progress_cb:
                progress_cb(stage, msg, pct)

        def _check_cancel() -> None:
            if cancel_event is not None and cancel_event.is_set():
                self.store.update_run_status(rid, RunStatus.CANCELLED, "cancelled")
                raise InterruptedError("Scan cancelled by operator")

        # 1. Discovery
        _notify("discovery", "Evaluating declared systems and environment classes...", 10)
        disc = discover_from_estate_config(cfg)
        _check_cancel()

        # 2. Extraction (streaming, catalog-only RO enforcement, error isolation)
        _notify("extraction", f"Extracting metadata from {len(disc.in_scope_systems)} system(s)...", 25)
        all_datasets: list[DatasetRecord] = []
        all_fields: list[FieldRecord] = []
        all_constraints = []
        all_codesets = []
        all_lineage: list[LineageEdge] = []
        coverage_entries: list[SystemCoverageEntry] = []
        behavior_windows: list[BehaviorEvidenceWindow] = []
        profiled_systems: list[str] = []
        profile_sketches: dict[str, ProfileSketchRecord] = {}

        for sys_cfg in disc.in_scope_systems:
            _check_cancel()
            try:
                dialect_pack = get_dialect(sys_cfg.dialect)
                pw = self.secrets.resolve(sys_cfg.secret_ref) if sys_cfg.secret_ref else None
                # A4: Incremental rescan via dialect catalog fingerprint (synthetic + live Postgres)
                live_fp: str | None = None
                if incremental:
                    live_fp = dialect_pack.compute_catalog_fingerprint(sys_cfg, password=pw)
                    if live_fp:
                        prev_fp_info = self.store.get_system_fingerprint(
                            self.project_id, sys_cfg.system_id
                        )
                        if prev_fp_info and prev_fp_info[0] == live_fp:
                            prev_rid = prev_fp_info[1]
                            reused_ds = [
                                d for d in self.store.get_datasets(prev_rid)
                                if d.system_id == sys_cfg.system_id
                            ]
                            reused_f = [
                                f for f in self.store.get_fields(prev_rid)
                                if f.system_id == sys_cfg.system_id
                            ]
                            reused_c = [
                                c for c in self.store.get_constraints(prev_rid)
                                if c.system_id == sys_cfg.system_id
                            ]
                            reused_cs = [
                                cs for cs in self.store.get_codesets(prev_rid)
                                if cs.system_id == sys_cfg.system_id
                            ]
                            if reused_ds:
                                self.store.insert_datasets(rid, reused_ds)
                                self.store.insert_fields(rid, reused_f)
                                self.store.insert_constraints(rid, reused_c)
                                self.store.insert_codesets(rid, reused_cs)
                                all_datasets.extend(reused_ds)
                                all_fields.extend(reused_f)
                                all_constraints.extend(reused_c)
                                all_codesets.extend(reused_cs)
                                coverage_entries.append(
                                    SystemCoverageEntry(
                                        system_id=sys_cfg.system_id,
                                        logical_system=sys_cfg.logical_system,
                                        environment=sys_cfg.environment.value,
                                        state=CoverageState.SCANNED,
                                        in_scope_schemas=sys_cfg.in_scope_schemas,
                                        read_only_verified=True,
                                        tables_extracted=len(reused_ds),
                                        columns_extracted=len(reused_f),
                                        error=f"Incremental reuse (unchanged since {prev_rid})",
                                    )
                                )
                                continue

                ro_res = dialect_pack.test_connection_and_read_only(sys_cfg, password=pw)
                if not ro_res.passed and sys_cfg.read_only_override is None:
                    coverage_entries.append(
                        SystemCoverageEntry(
                            system_id=sys_cfg.system_id,
                            logical_system=sys_cfg.logical_system,
                            environment=sys_cfg.environment.value,
                            state=CoverageState.FOUND_BUT_NOT_READ,
                            in_scope_schemas=sys_cfg.in_scope_schemas,
                            read_only_verified=False,
                            error=ro_res.message,
                        )
                    )
                    continue

                if not ro_res.passed and sys_cfg.read_only_override is not None:
                    self.activity.record(
                        "read_only_override_applied",
                        sys_cfg.read_only_override.approved_by,
                        {
                            "run_id": rid,
                            "system_id": sys_cfg.system_id,
                            "reason": sys_cfg.read_only_override.reason,
                        },
                    )

                tbl_count = 0
                col_count = 0
                for batch in dialect_pack.extract_chunks(sys_cfg, password=pw):
                    _check_cancel()
                    # 3. Free-text-only sanitization
                    clean_ds: list[DatasetRecord] = []
                    san_events = []
                    for ds in batch.datasets:
                        cds, ev = sanitizer.sanitize_dataset(ds, rid)
                        clean_ds.append(cds)
                        san_events.extend(ev)

                    clean_fields: list[FieldRecord] = []
                    for fld in batch.fields:
                        cfld, ev = sanitizer.sanitize_field(fld, rid)
                        clean_fields.append(cfld)
                        san_events.extend(ev)

                    clean_fields = classify_fields_boilerplate(clean_fields, cfg.matching)

                    clean_cons = []
                    for con in batch.constraints:
                        ccon, ev = sanitizer.sanitize_constraint(con, rid)
                        clean_cons.append(ccon)
                        san_events.extend(ev)

                    # A5: Route code-set records through free-text sanitizer
                    clean_codesets = []
                    for cs in batch.codesets:
                        ccs, ev = sanitizer.sanitize_codeset(cs, rid)
                        clean_codesets.append(ccs)
                        san_events.extend(ev)

                    if san_events:
                        self.store.append_sanitization_events(san_events)

                    self.store.insert_datasets(rid, clean_ds)
                    self.store.insert_fields(rid, clean_fields)
                    self.store.insert_constraints(rid, clean_cons)
                    self.store.insert_codesets(rid, clean_codesets)
                    self.store.insert_lineage_edges(rid, batch.lineage_edges)

                    all_datasets.extend(clean_ds)
                    all_fields.extend(clean_fields)
                    all_constraints.extend(clean_cons)
                    all_codesets.extend(clean_codesets)
                    all_lineage.extend(batch.lineage_edges)
                    tbl_count += len(clean_ds)
                    col_count += len(clean_fields)

                coverage_entries.append(
                    SystemCoverageEntry(
                        system_id=sys_cfg.system_id,
                        logical_system=sys_cfg.logical_system,
                        environment=sys_cfg.environment.value,
                        state=CoverageState.SCANNED,
                        in_scope_schemas=sys_cfg.in_scope_schemas,
                        read_only_verified=ro_res.passed,
                        read_only_override_by=(
                            sys_cfg.read_only_override.approved_by
                            if sys_cfg.read_only_override
                            else None
                        ),
                        tables_extracted=tbl_count,
                        columns_extracted=col_count,
                    )
                )
                # Save catalog fingerprint for incremental rescan
                saved_fp = live_fp or dialect_pack.compute_catalog_fingerprint(sys_cfg, password=pw)
                if saved_fp:
                    self.store.save_system_fingerprint(
                        self.project_id, sys_cfg.system_id, saved_fp, rid
                    )
                else:
                    sys_sig = hashlib.sha256(
                        f"{sys_cfg.system_id}:{tbl_count}:{col_count}".encode()
                    ).hexdigest()
                    self.store.save_system_fingerprint(
                        self.project_id, sys_cfg.system_id, sys_sig, rid
                    )

                # Phase 4 / A4: per-system opt-in profiling sketches (records never move)
                if sys_cfg.enable_profiling:
                    sketches: list[ProfileSketchRecord] = []
                    if sys_cfg.synthetic_catalog_path:
                        sketches = compute_synthetic_profile_sketches(sys_cfg, all_fields)
                    elif hasattr(dialect_pack, "profile_fields"):
                        sketches = dialect_pack.profile_fields(sys_cfg, all_fields, password=pw)
                    if sketches:
                        self.store.save_profile_sketches(rid, sketches)
                        for sk in sketches:
                            profile_sketches[sk.field_urn] = sk
                        profiled_systems.append(sys_cfg.system_id)

                # Phase 2 Behavior Layer: parse query history / ETL SQL if declared
                if sys_cfg.query_history_path and Path(sys_cfg.query_history_path).exists():
                    def_schema = sys_cfg.in_scope_schemas[0] if sys_cfg.in_scope_schemas else "public"
                    beh_edges, beh_win = parse_query_history_file(
                        Path(sys_cfg.query_history_path),
                        system_id=sys_cfg.system_id,
                        default_schema=def_schema,
                    )
                    all_lineage.extend(beh_edges)
                    self.store.insert_lineage_edges(rid, beh_edges)
                    behavior_windows.append(beh_win)

                # Phase 2 AI Job 3: stored-procedure reading (sanitized)
                if (
                    ai_ctrl.is_active
                    and sys_cfg.stored_procedures_path
                    and Path(sys_cfg.stored_procedures_path).exists()
                ):
                    sp_sql = Path(sys_cfg.stored_procedures_path).read_text(encoding="utf-8")
                    def_schema = sys_cfg.in_scope_schemas[0] if sys_cfg.in_scope_schemas else "public"
                    sp_rels = ai_ctrl.analyze_stored_procedure(rid, sp_sql)
                    sp_edges: list[LineageEdge] = []
                    for rel in sp_rels:
                        src_t = str(rel.get("source_table", "")).strip()
                        tgt_t = str(rel.get("target_table", "")).strip()
                        if src_t and tgt_t:
                            s_sch, s_tbl = (src_t.split(".", 1) if "." in src_t else (def_schema, src_t))
                            t_sch, t_tbl = (tgt_t.split(".", 1) if "." in tgt_t else (def_schema, tgt_t))
                            u_src = urn_dataset(sys_cfg.system_id, s_sch, s_tbl)
                            u_tgt = urn_dataset(sys_cfg.system_id, t_sch, t_tbl)
                            sp_edges.append(
                                LineageEdge(
                                    edge_urn=urn_lineage(u_src, u_tgt) + ":stored_proc",
                                    source_urn=u_src,
                                    target_urn=u_tgt,
                                    edge_type=str(rel.get("edge_type") or "STORED_PROC_JOIN"),
                                    weight=1.0,
                                    metadata={
                                        "ai_generated": True,
                                        "ai_provider": provenance.ai_provider,
                                        "ai_model": provenance.ai_model,
                                        "join_columns": rel.get("join_columns", []),
                                    },
                                )
                            )
                    if sp_edges:
                        all_lineage.extend(sp_edges)
                        self.store.insert_lineage_edges(rid, sp_edges)
            except InterruptedError:
                raise
            except Exception as exc:
                # Failure semantics: failed system never fails the run
                coverage_entries.append(
                    SystemCoverageEntry(
                        system_id=sys_cfg.system_id,
                        logical_system=sys_cfg.logical_system,
                        environment=sys_cfg.environment.value,
                        state=CoverageState.DECLARED_BUT_NOT_REACHED,
                        in_scope_schemas=sys_cfg.in_scope_schemas,
                        read_only_verified=None,
                        error=str(exc),
                    )
                )

        # Declared out-of-environment systems recorded as found_but_not_read
        for other in disc.out_of_env_systems:
            coverage_entries.append(
                SystemCoverageEntry(
                    system_id=other.system_id,
                    logical_system=other.logical_system,
                    environment=other.environment.value,
                    state=CoverageState.FOUND_BUT_NOT_READ,
                    in_scope_schemas=other.in_scope_schemas,
                    error=f"Excluded from '{cfg.environment_class.value}' reconciliation class",
                )
            )

        # Add declared ETL lineage edges
        for etl in cfg.declared_etl_lineage:
            src = etl.get("source_urn")
            tgt = etl.get("target_urn")
            if src and tgt:
                edge = LineageEdge(
                    edge_urn=urn_lineage(src, tgt),
                    source_urn=src,
                    target_urn=tgt,
                    edge_type="DECLARED_ETL",
                    weight=1.0,
                )
                all_lineage.append(edge)
                self.store.insert_lineage_edges(rid, [edge])

        _notify("normalization", "Normalizing graph and preparing vocabulary...", 50)
        _check_cancel()

        # Optional AI Job 1 & Job 2: deduplicated vocabulary expansion & embeddings
        extra_abbrevs: dict[str, str] = {}
        embeddings: dict[str, list[float]] = {}
        if ai_ctrl.is_active:
            vocab_tokens: set[str] = set()
            unique_col_names: set[str] = set()
            for ds in all_datasets:
                vocab_tokens.update(tokenize_identifier(ds.table_name))
            for fld in all_fields:
                if not fld.is_boilerplate:
                    vocab_tokens.update(tokenize_identifier(fld.column_name))
                    unique_col_names.add(fld.column_name.lower())
            extra_abbrevs = ai_ctrl.expand_abbreviations(rid, sorted(vocab_tokens))
            embeddings = ai_ctrl.compute_embeddings(rid, sorted(unique_col_names))

        # 4. Matching, Cohesion Clustering & Conflicts
        _notify("matching", "Blocking, scoring, cohesion clustering, and conflict detection...", 72)
        _check_cancel()
        decisions = self.store.list_decisions()
        latest_w = self.store.get_latest_scorer_weights(self.project_id)
        scorer_weights = ScorerWeights(**latest_w["weights"]) if latest_w else None
        match_res = run_matching_pipeline(
            all_datasets,
            all_fields,
            all_lineage,
            cfg.matching,
            decisions=decisions,
            extra_abbreviations=extra_abbrevs or None,
            embeddings=embeddings or None,
            profile_sketches=profile_sketches or None,
            scorer_weights=scorer_weights,
            reduced_signal=not ai_ctrl.is_active,
            ai_provider=provenance.ai_provider,
            ai_model=provenance.ai_model,
        )

        # Optional AI Jobs 4 & 5: definition & conflict question drafting (fenced)
        concepts = match_res.concepts
        conflicts = match_res.conflicts
        if ai_ctrl.is_active:
            enriched_concepts: list[ConceptRecord] = []
            for concept in concepts:
                summaries = [
                    f"{m.system_id}.{m.schema_name}.{m.table_name}"
                    + (f".{m.column_name}" if m.column_name else "")
                    for m in concept.members
                ]
                defn = ai_ctrl.draft_definition(rid, concept.name, summaries)
                if defn:
                    enriched_concepts.append(
                        concept.model_copy(
                            update={
                                "definition": defn,
                                "definition_ai_generated": True,
                                "definition_ai_provider": provenance.ai_provider,
                                "definition_ai_model": provenance.ai_model,
                            }
                        )
                    )
                else:
                    enriched_concepts.append(concept)
            concepts = enriched_concepts

            enriched_conflicts: list[ConflictRecord] = []
            for cfl in conflicts:
                q = ai_ctrl.draft_conflict_question(
                    rid, cfl.concept_name, cfl.conflict_type, cfl.definitions
                )
                if q:
                    enriched_conflicts.append(
                        cfl.model_copy(
                            update={
                                "question": q,
                                "question_ai_generated": True,
                                "question_ai_provider": provenance.ai_provider,
                                "question_ai_model": provenance.ai_model,
                            }
                        )
                    )
                else:
                    enriched_conflicts.append(cfl)
            conflicts = enriched_conflicts

        self.store.insert_pair_scores(rid, match_res.pair_scores)
        self.store.insert_concepts(rid, concepts)
        self.store.insert_conflicts(rid, conflicts)
        self.store.save_coverage_entries(rid, coverage_entries)
        self.store.save_behavior_windows(rid, behavior_windows)

        # 5. Versioned Outputs & Ed25519 + JCS Signing
        _notify("outputs", "Rendering dossier, exports, and signing coverage statement...", 90)
        _check_cancel()
        cov_payload = CoverageStatementPayload(
            run_provenance=provenance,
            project_id=self.project_id,
            environment_class=cfg.environment_class.value,
            systems=sorted(coverage_entries, key=lambda s: s.system_id),
            environment_copies=disc.environment_copies,
            profiled_systems=sorted(profiled_systems),
            behavior_windows=behavior_windows,
            ai_contribution={
                "enabled": provenance.ai_enabled,
                "provider": provenance.ai_provider,
                "model": provenance.ai_model,
                "version": provenance.ai_version,
                "calls_made": ai_ctrl.calls_made,
                "cache_hits": ai_ctrl.cache_hits,
                "estimated_cost_usd": round(ai_ctrl.spent_usd, 6),
            },
        )
        signed_cov = sign_coverage_statement(cov_payload, self.keypair)

        run_out_dir = output_dir or (self.runs_dir / rid)
        xref_doc = build_cross_reference_doc(provenance, concepts)
        dq_doc = build_decision_queue_doc(provenance, conflicts)
        so_doc = build_single_occurrence_doc(provenance, all_datasets, all_fields)
        so_findings = list(so_doc["findings"])
        xref_json, xref_csv = write_cross_reference_files(run_out_dir, xref_doc)
        dq_json, dq_csv = write_decision_queue_files(run_out_dir, dq_doc)
        so_json, so_csv = write_single_occurrence_files(run_out_dir, so_doc)
        cov_json = write_signed_coverage_statement(run_out_dir, signed_cov)
        cov_pdf = render_coverage_statement_pdf(run_out_dir / "coverage_statement.pdf", signed_cov)
        dossier_html = render_dossier_html(
            run_out_dir / "dossier.html",
            provenance=provenance,
            coverage=signed_cov,
            concepts=concepts,
            conflicts=conflicts,
            orphan_datasets=match_res.orphan_datasets,
            orphan_fields=match_res.orphan_fields,
            boilerplate_fields=match_res.boilerplate_fields,
            single_occurrence_findings=so_findings,
        )
        dossier_pdf = render_dossier_pdf(
            run_out_dir / "dossier.pdf",
            provenance=provenance,
            coverage=signed_cov,
            concepts=concepts,
            conflicts=conflicts,
            orphan_datasets=match_res.orphan_datasets,
            orphan_fields=match_res.orphan_fields,
            boilerplate_fields=match_res.boilerplate_fields,
            single_occurrence_findings=so_findings,
        )

        self.store.update_run_status(rid, RunStatus.COMPLETED, "completed")
        if progress_cb:
            progress_cb("completed", "Scan completed and coverage statement signed.", 100)

        return ScanResult(
            run_id=rid,
            status=RunStatus.COMPLETED,
            provenance=provenance,
            coverage=signed_cov,
            concepts=concepts,
            conflicts=conflicts,
            orphan_datasets=match_res.orphan_datasets,
            orphan_fields=match_res.orphan_fields,
            boilerplate_fields=match_res.boilerplate_fields,
            single_occurrence_findings=so_findings,
            reopened_decision_ids=match_res.reopened_decision_ids,
            artifacts={
                "dossier_html": dossier_html,
                "dossier_pdf": dossier_pdf,
                "cross_reference_json": xref_json,
                "cross_reference_csv": xref_csv,
                "decision_queue_json": dq_json,
                "decision_queue_csv": dq_csv,
                "single_occurrence_json": so_json,
                "single_occurrence_csv": so_csv,
                "coverage_statement_json": cov_json,
                "coverage_statement_pdf": cov_pdf,
            },
        )

    def export_run(self, run_id: str, target_dir: Path) -> dict[str, Path]:
        """Copy or materialize standalone artifacts for a completed run."""
        src_dir = _safe_child_path(self.runs_dir, run_id)
        if not src_dir.exists():
            raise FileNotFoundError(f"Artifacts for run '{run_id}' not found in {src_dir}")
        target_dir.mkdir(parents=True, exist_ok=True)
        exported: dict[str, Path] = {}
        for item in sorted(src_dir.iterdir()):
            if item.is_file():
                dest = target_dir / item.name
                dest.write_bytes(item.read_bytes())
                exported[item.name] = dest
        return exported

    def export_build_pack(
        self,
        run_id: str,
        output_path: Path | str,
        *,
        actor: str,
        as_zip: bool = False,
        renderers: tuple[BuildPackRenderer, ...] = DEFAULT_RENDERERS,
    ) -> BuildPackExportResult:
        """Export a signed Ontology Build Pack from decided concepts for a completed run.

        Generated strictly from stored DuckDB run data and the run's coverage statement
        hash — performs zero rescanning and zero extractor calls.
        """
        cfg = self.load_config()
        estate_name = cfg.project_name if cfg else self.project_id
        cov_path = _safe_child_path(self.runs_dir, run_id, "coverage_statement.json")
        res = export_ontology_build_pack(
            self.store,
            project_id=self.project_id,
            estate_name=estate_name,
            run_id=run_id,
            output_path=Path(output_path),
            keypair=self.keypair,
            exported_by=actor,
            scanner_version=SCANNER_VERSION,
            coverage_statement_path=cov_path if cov_path.exists() else None,
            as_zip=as_zip,
            renderers=renderers,
        )
        self.activity.record(
            "build_pack_exported",
            actor,
            {
                "run_id": run_id,
                "output_path": str(res.output_path),
                "as_zip": res.as_zip,
                "manifest_hash": res.manifest_sha256,
                "decided_objects": res.decided_objects,
                "decided_properties": res.decided_properties,
                "decided_links": res.decided_links,
                "candidate_concepts": res.candidate_concepts,
                "renderings": res.renderings,
            },
        )
        return res


class Concordance:
    """Top-level SDK client managing multiple isolated G1 Concordance projects."""

    def __init__(self, data_dir: Path | str = ".concordance") -> None:
        self.data_dir = Path(data_dir).resolve()
        self.projects_root = self.data_dir / "projects"
        self.projects_root.mkdir(parents=True, exist_ok=True)

    def list_projects(self) -> list[str]:
        return sorted(p.name for p in self.projects_root.iterdir() if p.is_dir())

    def open_project(self, project_id: str) -> Project:
        clean_id = project_id.strip().lower().replace(" ", "_")
        if not clean_id or not _SAFE_SEGMENT_RE.match(clean_id) or ".." in clean_id:
            raise ValueError(f"Invalid project_id: {project_id!r}")
        project_dir = _safe_child_path(self.projects_root, clean_id)
        return Project(clean_id, project_dir)

    def create_project(self, project_id: str, config: EstateConfig, *, actor: str) -> Project:
        proj = self.open_project(project_id)
        proj.save_config(config, actor=actor)
        return proj


def verify_coverage_statement(
    statement_path: Path | str,
    *,
    trusted_fingerprint: str | None = None,
) -> VerificationResult:
    """Verify a signed coverage_statement.json file standalone."""
    doc = json.loads(Path(statement_path).read_text(encoding="utf-8"))
    return verify_coverage_statement_dict(doc, trusted_fingerprint=trusted_fingerprint)
