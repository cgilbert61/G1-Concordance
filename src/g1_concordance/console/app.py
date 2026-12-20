"""Local Setup Console FastAPI application (Phase 1).

Localhost-only web UI (nothing hosted, nothing phones home, zero external CDNs).
Protected by a local access token/password set at first run. All secrets APIs
are strictly write-only.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from g1_concordance.ai import (
    AVAILABLE_GEMINI_MODELS,
    PROVIDER_TERMS_NOTICES,
    has_valid_terms_acknowledgement,
)
from g1_concordance.config import parse_systems_csv
from g1_concordance.models import (
    DecisionVerdict,
    EstateConfig,
    RunStatus,
    SystemConfig,
    utc_now_iso,
)
from g1_concordance.plugins import get_dialect
from g1_concordance.project_bundle import export_project_bundle, import_project_bundle
from g1_concordance.sample_estate import materialize_sample_estate
from g1_concordance.sdk import Concordance
from g1_concordance.security import ConsoleAuthManager, verify_coverage_statement_dict

SESSION_COOKIE = "g1c_session"
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"
_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")


def _safe_id(value: str, label: str = "id") -> str:
    clean = value.strip()
    if not clean or not _SAFE_ID_RE.match(clean) or ".." in clean:
        raise HTTPException(status_code=400, detail=f"Invalid {label}")
    return clean


def _safe_subpath(base_dir: Path, *segments: str) -> Path:
    """Resolve child path under base_dir using os.path.normpath + startswith barrier."""
    base_real = os.path.realpath(str(base_dir))
    for seg in segments:
        if not seg or not _SAFE_ID_RE.match(seg) or ".." in seg:
            raise HTTPException(status_code=400, detail="Invalid path segment")
    fullpath = os.path.normpath(os.path.join(base_real, *segments))
    if not fullpath.startswith(base_real + os.sep):
        raise HTTPException(status_code=400, detail="Path traversal blocked")
    return Path(fullpath)


class AuthSetupRequest(BaseModel):
    access_secret: str = Field(..., min_length=8)
    passphrase: str | None = None
    actor: str = Field(default="Operator", min_length=1)


class AuthLoginRequest(BaseModel):
    access_secret: str = Field(..., min_length=1)


class CreateProjectRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    project_name: str = Field(..., min_length=1)
    environment_class: str = "production"
    actor: str = Field(..., min_length=1)


class SaveConfigRequest(BaseModel):
    config: EstateConfig
    actor: str = Field(..., min_length=1)
    gemini_api_key: str | None = None
    passphrase: str | None = None


class BulkImportRequest(BaseModel):
    format: str = Field(..., pattern="^(csv|yaml)$")
    content: str = Field(..., min_length=1)


class TestSystemsRequest(BaseModel):
    systems: list[SystemConfig]


class StartScanRequest(BaseModel):
    no_ai: bool = False
    actor: str = Field(default="Operator", min_length=1)


class RotateKeyRequest(BaseModel):
    actor: str = Field(..., min_length=1)


class SetSecretRequest(BaseModel):
    name: str = Field(..., min_length=1)
    value: str = Field(..., min_length=1)
    passphrase: str | None = None
    actor: str = Field(..., min_length=1)


class RecordDecisionsRequest(BaseModel):
    conflict_ids: list[str] = Field(..., min_length=1)
    verdict: str = Field(..., pattern="^(SAME_CONCEPT|DIFFERENT_CONCEPT)$")
    decider_name: str = Field(..., min_length=1)
    rationale: str = ""


class ImportPacketsRequest(BaseModel):
    packets: list[dict[str, Any]]
    actor: str = Field(..., min_length=1)


class RetrainRequest(BaseModel):
    actor: str = Field(..., min_length=1)


class ImportBundleRequest(BaseModel):
    bundle: dict[str, Any]
    target_project_id: str | None = None
    actor: str = Field(..., min_length=1)


class ExportBuildPackRequest(BaseModel):
    actor: str = Field(default="Operator", min_length=1)


class _RunTracker:
    def __init__(self, run_id: str, project_id: str) -> None:
        self.run_id = run_id
        self.project_id = project_id
        self.cancel_event = threading.Event()
        self.events: list[dict[str, Any]] = []
        self.done = threading.Event()
        self.error: str | None = None

    def push(self, stage: str, message: str, percent: int) -> None:
        self.events.append(
            {
                "run_id": self.run_id,
                "stage": stage,
                "message": message,
                "percent": percent,
                "timestamp": utc_now_iso(),
            }
        )


def create_app(data_dir: Path | str = ".concordance") -> FastAPI:
    """Create the authenticated localhost Setup Console FastAPI application."""
    root = Path(data_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    concordance = Concordance(root)
    auth = ConsoleAuthManager(root / "console_auth.json")
    trackers: dict[str, _RunTracker] = {}
    trackers_lock = threading.Lock()
    executor = ThreadPoolExecutor(max_workers=2)

    app = FastAPI(
        title="G1 Concordance — Local Setup Console",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
    )

    def _require_auth(request: Request) -> None:
        if not auth.is_initialized:
            raise HTTPException(status_code=401, detail="Console authentication not initialized")
        cookie_tok = request.cookies.get(SESSION_COOKIE)
        if auth.verify_session_token(cookie_tok):
            return
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            bearer = auth_header[7:].strip()
            if auth.verify_session_token(bearer) or auth.verify_secret(bearer):
                return
        raise HTTPException(status_code=401, detail="Authentication required")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html = (TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(content=html)

    @app.get("/static/g1_logo.png")
    def g1_logo() -> FileResponse:
        logo_path = STATIC_DIR / "g1_logo.png"
        if not logo_path.exists():
            raise HTTPException(status_code=404, detail="G1 logo asset not found")
        return FileResponse(logo_path, media_type="image/png")

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "service": "g1-concordance-console", "version": "0.1.0"}

    # ------------------------------------------------------------------
    # Authentication endpoints
    # ------------------------------------------------------------------
    @app.get("/api/auth/status")
    def auth_status(request: Request) -> dict[str, Any]:
        authed = False
        if auth.is_initialized:
            tok = request.cookies.get(SESSION_COOKIE)
            authed = auth.verify_session_token(tok)
        return {
            "initialized": auth.is_initialized,
            "authenticated": authed,
            "available_gemini_models": AVAILABLE_GEMINI_MODELS,
            "provider_terms": PROVIDER_TERMS_NOTICES,
        }

    @app.post("/api/auth/setup")
    def auth_setup(req: AuthSetupRequest, response: Response) -> dict[str, Any]:
        if auth.is_initialized:
            raise HTTPException(status_code=409, detail="Console authentication already initialized")
        auth.initialize(req.access_secret)
        token = auth.issue_session_token()
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return {"ok": True, "token": token}

    @app.post("/api/auth/login")
    def auth_login(req: AuthLoginRequest, response: Response) -> dict[str, Any]:
        if not auth.is_initialized:
            raise HTTPException(status_code=400, detail="Console not yet initialized")
        if not auth.verify_secret(req.access_secret):
            raise HTTPException(status_code=401, detail="Invalid access token/password")
        token = auth.issue_session_token()
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return {"ok": True, "token": token}

    @app.post("/api/auth/logout")
    def auth_logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    # ------------------------------------------------------------------
    # Projects & Estate Home View
    # ------------------------------------------------------------------
    @app.get("/api/projects", dependencies=[Depends(_require_auth)])
    def list_projects() -> dict[str, Any]:
        return {"projects": concordance.list_projects()}

    @app.post("/api/projects", dependencies=[Depends(_require_auth)])
    def create_project(req: CreateProjectRequest) -> dict[str, Any]:
        cfg = EstateConfig(
            project_name=req.project_name,
            environment_class=req.environment_class,  # type: ignore[arg-type]
            systems=[],
        )
        proj = concordance.create_project(req.project_id, cfg, actor=req.actor)
        try:
            return {"project_id": proj.project_id, "fingerprint": proj.keypair.fingerprint}
        finally:
            proj.close()

    @app.post("/api/projects/{project_id}/sample-estate", dependencies=[Depends(_require_auth)])
    def load_sample_estate(project_id: str, actor: str = "Operator") -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            cfg = materialize_sample_estate(proj.project_dir / "sample_catalogs")
            proj.save_config(cfg, actor=actor)
            return {
                "project_id": proj.project_id,
                "config": cfg.model_dump(mode="json"),
            }
        finally:
            proj.close()

    @app.get("/api/projects/{project_id}/home", dependencies=[Depends(_require_auth)])
    def project_home(project_id: str) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            cfg = proj.load_config()
            runs = proj.graph.list_runs()
            latest = runs[0] if runs else None
            decisions = proj.graph.list_decisions()
            summary: dict[str, Any] = {
                "project_id": proj.project_id,
                "project_name": cfg.project_name if cfg else proj.project_id,
                "environment_class": cfg.environment_class.value if cfg else "production",
                "configured_systems": len(cfg.systems) if cfg else 0,
                "signing_fingerprint": proj.keypair.fingerprint,
                "mldsa65_fingerprint": proj.keypair.mldsa65_fingerprint,
                "latest_run": latest,
                "run_count": len(runs),
                "systems_scanned": 0,
                "systems_total": len(cfg.systems) if cfg else 0,
                "concepts_found": 0,
                "conflicts_open": 0,
                "conflicts_decided": len([d for d in decisions if not d.reopened]),
                "single_occurrence_count": 0,
                "coverage_percent": 0.0,
            }
            if latest:
                rid = latest["run_id"]
                cov = proj.graph.get_coverage(rid)
                concepts = proj.graph.get_concepts(rid)
                conflicts = proj.graph.get_conflicts(rid)
                scanned = sum(1 for c in cov if c.state.value == "scanned")
                total = len(cov)
                summary["systems_scanned"] = scanned
                summary["systems_total"] = total
                summary["concepts_found"] = len(concepts)
                summary["conflicts_open"] = len(conflicts)
                summary["coverage_percent"] = round((scanned / total) * 100.0, 1) if total else 0.0
                so_path = proj.runs_dir / rid / "single_occurrence.json"
                if so_path.exists():
                    so_doc = json.loads(so_path.read_text(encoding="utf-8"))
                    summary["single_occurrence_count"] = len(so_doc.get("findings", []))
            return summary
        finally:
            proj.close()

    # ------------------------------------------------------------------
    # Configuration, Bulk Import & Connection Testing
    # ------------------------------------------------------------------
    @app.get("/api/projects/{project_id}/config", dependencies=[Depends(_require_auth)])
    def get_config(project_id: str) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            cfg = proj.load_config()
            # Strictly write-only secret metadata
            secrets_meta = proj.secrets.list_keys() if proj.secrets.is_unlocked else []
            return {
                "config": cfg.model_dump(mode="json") if cfg else None,
                "secrets_store_exists": proj.secrets.store_path.exists(),
                "secrets": secrets_meta,
            }
        finally:
            proj.close()

    @app.put("/api/projects/{project_id}/config", dependencies=[Depends(_require_auth)])
    def put_config(project_id: str, req: SaveConfigRequest) -> dict[str, Any]:
        # A2: Enforce real provider-terms acknowledgement (never auto-acknowledge)
        if req.config.ai.enabled and not has_valid_terms_acknowledgement(
            req.config.ai, req.config.ai.provider
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Explicit provider-terms acknowledgement (terms_acknowledged, "
                    "terms_acknowledged_by, terms_acknowledged_at, terms_acknowledged_provider) "
                    "is required before enabling external AI."
                ),
            )
        proj = concordance.open_project(project_id)
        try:
            if req.gemini_api_key:
                pw = req.passphrase or "local-console-passphrase"
                if not proj.secrets.is_unlocked:
                    proj.secrets.unlock(pw)
                proj.secrets.set_secret("gemini_api_key", req.gemini_api_key)
                proj.activity.record(
                    "ai_provider_key_updated",
                    req.actor,
                    {"provider": "gemini", "configured": True},
                )
            proj.save_config(req.config, actor=req.actor)
            return {"ok": True, "configured_systems": len(req.config.systems)}
        finally:
            proj.close()

    @app.post("/api/projects/{project_id}/estimate-ai-cost", dependencies=[Depends(_require_auth)])
    def estimate_ai_cost_endpoint(project_id: str) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            cfg = proj.load_config()
            if cfg is None:
                raise HTTPException(status_code=400, detail="Project has no estate configuration yet")
            est = proj.estimate_ai_cost(cfg)
            return {
                "unique_tokens": est.unique_tokens,
                "concept_count": est.concept_count,
                "conflict_count": est.conflict_count,
                "estimated_input_tokens": est.estimated_input_tokens,
                "estimated_output_tokens": est.estimated_output_tokens,
                "estimated_cost_usd": est.estimated_cost_usd,
                "within_cap": est.within_cap,
                "max_cost_usd": est.max_cost_usd,
                "ai_enabled": cfg.ai.enabled,
            }
        finally:
            proj.close()

    @app.post("/api/projects/{project_id}/secrets", dependencies=[Depends(_require_auth)])
    def set_secret(project_id: str, req: SetSecretRequest) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            pw = req.passphrase or "local-console-passphrase"
            if not proj.secrets.is_unlocked:
                proj.secrets.unlock(pw)
            proj.secrets.set_secret(req.name, req.value)
            proj.activity.record(
                "secret_updated", req.actor, {"secret_name": req.name, "configured": True}
            )
            return {"name": req.name, "configured": True}
        finally:
            proj.close()

    @app.post("/api/projects/{project_id}/systems/import", dependencies=[Depends(_require_auth)])
    def bulk_import_systems(project_id: str, req: BulkImportRequest) -> dict[str, Any]:
        try:
            if req.format == "csv":
                systems = parse_systems_csv(req.content)
            else:
                raw = yaml.safe_load(req.content)
                if isinstance(raw, dict) and "systems" in raw:
                    systems = [SystemConfig.model_validate(s) for s in raw["systems"]]
                elif isinstance(raw, list):
                    systems = [SystemConfig.model_validate(s) for s in raw]
                else:
                    raise ValueError("YAML must be a list of systems or an object with 'systems'")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Import parse error: {exc}") from exc
        return {"systems": [s.model_dump(mode="json") for s in systems]}

    @app.post("/api/projects/{project_id}/systems/test", dependencies=[Depends(_require_auth)])
    def test_systems(project_id: str, req: TestSystemsRequest) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            results: list[dict[str, Any]] = []
            for sys_cfg in req.systems:
                try:
                    pack = get_dialect(sys_cfg.dialect)
                    pw = (
                        proj.secrets.resolve(sys_cfg.secret_ref)
                        if (sys_cfg.secret_ref and (sys_cfg.secret_ref.startswith(("env:", "file:")) or proj.secrets.is_unlocked))
                        else None
                    )
                    ro = pack.test_connection_and_read_only(sys_cfg, password=pw)
                    results.append(
                        {
                            "system_id": sys_cfg.system_id,
                            "reachable": True,
                            "read_only_passed": ro.passed,
                            "write_privileges": ro.write_privileges,
                            "message": ro.message,
                        }
                    )
                except Exception as exc:
                    results.append(
                        {
                            "system_id": sys_cfg.system_id,
                            "reachable": False,
                            "read_only_passed": False,
                            "write_privileges": [],
                            "message": str(exc),
                        }
                    )
            return {"results": results}
        finally:
            proj.close()

    # ------------------------------------------------------------------
    # Run Execution, SSE Progress, Cancel/Resume, History & Downloads
    # ------------------------------------------------------------------
    def _launch_background_scan(project_id: str, no_ai: bool) -> str:
        rid = f"run_{uuid.uuid4().hex[:12]}"
        tracker = _RunTracker(rid, project_id)
        tracker.push("queued", "Scan queued...", 0)
        with trackers_lock:
            trackers[rid] = tracker

        def _worker() -> None:
            proj = concordance.open_project(project_id)
            try:
                proj.run_scan(
                    no_ai=no_ai,
                    run_id=rid,
                    cancel_event=tracker.cancel_event,
                    progress_cb=tracker.push,
                )
            except InterruptedError:
                tracker.push("cancelled", "Scan cancelled by operator.", 100)
            except Exception as exc:
                tracker.error = str(exc)
                proj.store.update_run_status(rid, RunStatus.FAILED, "failed", error=str(exc))
                tracker.push("failed", f"Scan failed: {exc}", 100)
            finally:
                proj.close()
                tracker.done.set()

        executor.submit(_worker)
        return rid

    @app.post("/api/projects/{project_id}/runs", dependencies=[Depends(_require_auth)])
    def start_run(project_id: str, req: StartScanRequest) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            if proj.load_config() is None:
                raise HTTPException(status_code=400, detail="Project has no estate configuration yet")
        finally:
            proj.close()
        rid = _launch_background_scan(project_id, req.no_ai)
        return {"run_id": rid, "status": "running"}

    @app.get("/api/projects/{project_id}/runs", dependencies=[Depends(_require_auth)])
    def list_runs(project_id: str) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            return {"runs": proj.graph.list_runs()}
        finally:
            proj.close()

    @app.get("/api/projects/{project_id}/runs/{run_id}", dependencies=[Depends(_require_auth)])
    def get_run(project_id: str, run_id: str) -> dict[str, Any]:
        with trackers_lock:
            tracker = trackers.get(run_id)
        if tracker is not None and not tracker.done.is_set():
            latest_ev = tracker.events[-1] if tracker.events else {"stage": "queued"}
            return {
                "run": {
                    "run_id": run_id,
                    "project_id": project_id,
                    "status": "running",
                    "stage": latest_ev["stage"],
                }
            }
        proj = concordance.open_project(project_id)
        try:
            run = proj.graph.get_run(run_id)
            if not run:
                raise HTTPException(status_code=404, detail="Run not found")
            return {"run": run}
        finally:
            proj.close()

    @app.post("/api/runs/{run_id}/cancel", dependencies=[Depends(_require_auth)])
    def cancel_run(run_id: str) -> dict[str, Any]:
        with trackers_lock:
            tracker = trackers.get(run_id)
        if not tracker:
            raise HTTPException(status_code=404, detail="Active run not found")
        tracker.cancel_event.set()
        return {"run_id": run_id, "cancel_requested": True}

    @app.post("/api/projects/{project_id}/runs/{run_id}/rerun", dependencies=[Depends(_require_auth)])
    def rerun(project_id: str, run_id: str, no_ai: bool = False) -> dict[str, Any]:
        new_rid = _launch_background_scan(project_id, no_ai)
        return {"previous_run_id": run_id, "run_id": new_rid, "status": "running"}

    @app.get("/api/runs/{run_id}/events", dependencies=[Depends(_require_auth)])
    async def run_events(run_id: str) -> StreamingResponse:
        async def _stream():
            idx = 0
            while True:
                with trackers_lock:
                    tracker = trackers.get(run_id)
                if tracker is None:
                    yield f"data: {json.dumps({'stage': 'completed', 'message': 'Run finished', 'percent': 100})}\n\n"
                    break
                while idx < len(tracker.events):
                    ev = tracker.events[idx]
                    idx += 1
                    yield f"data: {json.dumps(ev)}\n\n"
                if tracker.done.is_set():
                    break
                await asyncio.sleep(0.25)

        return StreamingResponse(_stream(), media_type="text/event-stream")

    @app.get("/api/projects/{project_id}/runs/{run_id}/coverage", dependencies=[Depends(_require_auth)])
    def get_coverage(project_id: str, run_id: str) -> dict[str, Any]:
        proj = concordance.open_project(_safe_id(project_id, "project_id"))
        try:
            cov_path = _safe_subpath(proj.runs_dir, _safe_id(run_id, "run_id"), "coverage_statement.json")
            if not cov_path.exists():
                raise HTTPException(status_code=404, detail="Coverage statement not found")
            doc = json.loads(cov_path.read_text(encoding="utf-8"))
            ver = verify_coverage_statement_dict(doc)
            return {
                "coverage": doc,
                "verification": {
                    "valid": ver.valid,
                    "tamper_evident_ok": ver.tamper_evident_ok,
                    "signature_status": ver.signature_status,
                    "dual_verified": ver.dual_verified,
                    "verified_algorithms": list(ver.verified_algorithms),
                    "fingerprint": ver.fingerprint,
                    "mldsa65_fingerprint": ver.mldsa65_fingerprint,
                    "reason": ver.reason,
                },
            }
        finally:
            proj.close()

    @app.get(
        "/api/projects/{project_id}/runs/{run_id}/artifacts/{filename}",
        dependencies=[Depends(_require_auth)],
    )
    def download_artifact(project_id: str, run_id: str, filename: str) -> FileResponse:
        allowed = {
            "dossier.html",
            "dossier.pdf",
            "cross_reference.json",
            "cross_reference.csv",
            "decision_queue.json",
            "decision_queue.csv",
            "single_occurrence.json",
            "single_occurrence.csv",
            "coverage_statement.json",
            "coverage_statement.pdf",
        }
        if filename not in allowed:
            raise HTTPException(status_code=400, detail="Unsupported artifact name")
        proj = concordance.open_project(_safe_id(project_id, "project_id"))
        try:
            path = _safe_subpath(proj.runs_dir, _safe_id(run_id, "run_id"), filename)
            if not path.exists():
                raise HTTPException(status_code=404, detail="Artifact not found")
            return FileResponse(path, filename=filename)
        finally:
            proj.close()

    @app.post(
        "/api/projects/{project_id}/runs/{run_id}/build-pack",
        dependencies=[Depends(_require_auth)],
    )
    def export_run_build_pack(
        project_id: str,
        run_id: str,
        req: ExportBuildPackRequest | None = None,
    ) -> FileResponse:
        actor = (req.actor if req is not None else "Operator").strip() or "Operator"
        safe_rid = _safe_id(run_id, "run_id")
        proj = concordance.open_project(_safe_id(project_id, "project_id"))
        try:
            run_rec = proj.graph.get_run(safe_rid)
            if not run_rec:
                raise HTTPException(status_code=404, detail="Run not found")
            dest_zip = _safe_subpath(proj.runs_dir, safe_rid, f"ontology_build_pack_{safe_rid}.zip")
            proj.export_build_pack(safe_rid, dest_zip, actor=actor, as_zip=True)
            return FileResponse(
                dest_zip,
                filename=dest_zip.name,
                media_type="application/zip",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            proj.close()

    # ------------------------------------------------------------------
    # Activity Log, AI Audit Log & Signing Keys
    # ------------------------------------------------------------------
    @app.get("/api/projects/{project_id}/activity", dependencies=[Depends(_require_auth)])
    def get_activity(project_id: str) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            return {"entries": [e.model_dump(mode="json") for e in proj.graph.list_activity()]}
        finally:
            proj.close()

    @app.get("/api/projects/{project_id}/ai-audit", dependencies=[Depends(_require_auth)])
    def get_ai_audit(project_id: str, run_id: str | None = None) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            return {
                "entries": [e.model_dump(mode="json") for e in proj.graph.list_ai_audit(run_id)]
            }
        finally:
            proj.close()

    @app.get("/api/projects/{project_id}/keys", dependencies=[Depends(_require_auth)])
    def get_keys(project_id: str) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            return {
                "active_fingerprint": proj.keypair.fingerprint,
                "active_mldsa65_fingerprint": proj.keypair.mldsa65_fingerprint,
                "keys": proj.store.list_signing_keys(),
            }
        finally:
            proj.close()

    @app.post("/api/projects/{project_id}/keys/rotate", dependencies=[Depends(_require_auth)])
    def rotate_keys(project_id: str, req: RotateKeyRequest) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            new_kp, old_fp = proj.rotate_signing_key(actor=req.actor)
            return {"old_fingerprint": old_fp, "new_fingerprint": new_kp.fingerprint}
        finally:
            proj.close()

    # ------------------------------------------------------------------
    # Phase 4 Review Console: Concepts + Graph, Conflicts, Decisions, Packets, Search, Bundle, Retrain
    # ------------------------------------------------------------------
    @app.get("/api/projects/{project_id}/runs/{run_id}/concepts", dependencies=[Depends(_require_auth)])
    def get_run_concepts(project_id: str, run_id: str) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            concepts = proj.graph.get_concepts(run_id)
            lineage = proj.store.get_lineage_edges(run_id)
            return {
                "concepts": [c.model_dump(mode="json") for c in concepts],
                "edges": [e.model_dump(mode="json") for e in lineage],
            }
        finally:
            proj.close()

    @app.get("/api/projects/{project_id}/runs/{run_id}/conflicts", dependencies=[Depends(_require_auth)])
    def get_run_conflicts(project_id: str, run_id: str) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            conflicts = proj.graph.get_conflicts(run_id)
            decisions = proj.graph.list_decisions()
            return {
                "conflicts": [c.model_dump(mode="json") for c in conflicts],
                "decisions": [d.model_dump(mode="json") for d in decisions],
            }
        finally:
            proj.close()

    @app.post("/api/projects/{project_id}/runs/{run_id}/decisions", dependencies=[Depends(_require_auth)])
    def record_decisions(
        project_id: str, run_id: str, req: RecordDecisionsRequest
    ) -> dict[str, Any]:
        if not req.decider_name.strip():
            raise HTTPException(
                status_code=400, detail="Named decider_name is required; anonymous decisions are rejected."
            )
        proj = concordance.open_project(project_id)
        try:
            cfl_by_id = {c.conflict_id: c for c in proj.graph.get_conflicts(run_id)}
            selected = [cfl_by_id[cid] for cid in req.conflict_ids if cid in cfl_by_id]
            if not selected:
                raise HTTPException(status_code=404, detail="No matching conflicts found")
            recs = proj.decisions.record_bulk_decisions(
                selected,
                verdict=DecisionVerdict(req.verdict),
                decider_name=req.decider_name,
                rationale=req.rationale,
            )
            return {
                "recorded": len(recs),
                "decisions": [r.model_dump(mode="json") for r in recs],
            }
        finally:
            proj.close()

    @app.post("/api/projects/{project_id}/runs/{run_id}/packets/export", dependencies=[Depends(_require_auth)])
    def export_packets(project_id: str, run_id: str) -> dict[str, Any]:
        safe_rid = _safe_id(run_id, "run_id")
        proj = concordance.open_project(_safe_id(project_id, "project_id"))
        try:
            pkt_dir = _safe_subpath(proj.runs_dir, safe_rid, "decision_packets")
            written = proj.decisions.export_owner_packets(safe_rid, pkt_dir)
            packets = [
                json.loads(path.read_text(encoding="utf-8"))
                for path in written.values()
            ]
            return {"packet_count": len(packets), "packets": packets}
        finally:
            proj.close()

    @app.post("/api/projects/{project_id}/runs/{run_id}/packets/import", dependencies=[Depends(_require_auth)])
    def import_packets(
        project_id: str, run_id: str, req: ImportPacketsRequest
    ) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            res = proj.decisions.import_completed_packets(
                run_id, req.packets, importer_actor=req.actor
            )
            return {
                "decisions_imported": res.decisions_imported,
                "collisions_detected": [c.model_dump(mode="json") for c in res.collisions_detected],
            }
        finally:
            proj.close()

    @app.get("/api/projects/{project_id}/search", dependencies=[Depends(_require_auth)])
    def search_project(
        project_id: str, q: str = "", kind: str | None = None, run_id: str | None = None
    ) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            hits = proj.graph.search(q, run_id=run_id, kind=kind)
            return {"query": q, "hits": hits}
        finally:
            proj.close()

    @app.get("/api/projects/{project_id}/runs/{run_id}/drift", dependencies=[Depends(_require_auth)])
    def run_drift(project_id: str, run_id: str) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            runs = proj.graph.list_runs()
            ids = [r["run_id"] for r in runs]
            if run_id not in ids:
                raise HTTPException(status_code=404, detail="Run not found")
            idx = ids.index(run_id)
            if idx + 1 >= len(ids):
                return {"prev_run_id": None, "curr_run_id": run_id, "diff": None}
            prev_id = ids[idx + 1]
            return {"prev_run_id": prev_id, "curr_run_id": run_id, "diff": proj.graph.diff_runs(prev_id, run_id)}
        finally:
            proj.close()

    @app.post("/api/projects/{project_id}/retrain", dependencies=[Depends(_require_auth)])
    def retrain_project(project_id: str, req: RetrainRequest) -> dict[str, Any]:
        proj = concordance.open_project(project_id)
        try:
            try:
                rep = proj.retrain_scorer(actor=req.actor)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "version": rep.version,
                "actor": rep.actor,
                "sample_count": rep.sample_count,
                "previous_weights": rep.previous_weights,
                "new_weights": rep.new_weights,
                "training_precision": rep.training_precision,
                "training_recall": rep.training_recall,
            }
        finally:
            proj.close()

    @app.get("/api/projects/{project_id}/export-bundle", dependencies=[Depends(_require_auth)])
    def export_bundle(project_id: str, actor: str = "Operator") -> dict[str, Any]:
        safe_pid = _safe_id(project_id, "project_id")
        proj = concordance.open_project(safe_pid)
        try:
            tmp_bundle = _safe_subpath(proj.project_dir, f"{safe_pid}.g1c.json")
            export_project_bundle(proj, tmp_bundle, actor=actor)
            return dict(json.loads(tmp_bundle.read_text(encoding="utf-8")))
        finally:
            proj.close()

    @app.post("/api/projects/import-bundle", dependencies=[Depends(_require_auth)])
    def import_bundle(req: ImportBundleRequest) -> dict[str, Any]:
        tmp_path = root / f"_import_{uuid.uuid4().hex[:8]}.g1c.json"
        try:
            tmp_path.write_text(json.dumps(req.bundle), encoding="utf-8")
            proj = import_project_bundle(
                concordance, tmp_path, actor=req.actor, target_project_id=req.target_project_id
            )
            try:
                return {"project_id": proj.project_id, "ok": True}
            finally:
                proj.close()
        finally:
            tmp_path.unlink(missing_ok=True)

    return app
