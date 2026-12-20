"""G1 Concordance CLI (`g1-concordance`).

Console actions are also CLI commands (`scan`, `rescan`, `export`, `verify-statement`,
`console`, `activity`, `secrets`) so scans belong in schedules and pipelines.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

import g1_concordance.extraction  # noqa: F401
from g1_concordance import __version__
from g1_concordance.config import load_estate_config
from g1_concordance.outputs import verify_build_pack
from g1_concordance.plugins import list_dialects
from g1_concordance.sample_estate import materialize_sample_estate
from g1_concordance.sdk import Concordance, verify_coverage_statement

app = typer.Typer(
    name="g1-concordance",
    help="G1 Concordance — Enterprise Reconciliation Scanner (G1163RT Security Labs).",
    no_args_is_help=True,
)
secrets_app = typer.Typer(help="Manage encrypted local target-system secrets.")
app.add_typer(secrets_app, name="secrets")
out = Console()


@app.callback(invoke_without_command=True)
def main_callback(
    ctx: typer.Context,
    check_mode: bool = typer.Option(
        False,
        "--check-mode",
        help="Verify installation, registered dialects, and environment readiness without modifying state.",
    ),
) -> None:
    if check_mode:
        info = {
            "package": "g1-concordance",
            "version": __version__,
            "registered_dialects": list_dialects(),
            "pdf_backend": "reportlab (pure-python)",
            "signing_spec": "dual-signed (Ed25519 + ML-DSA-65) over RFC8785-JCS",
        }
        out.print_json(json.dumps(info))
        raise typer.Exit(0)


@app.command("init")
def init_cmd(
    project: str = typer.Option("default", "--project", "-p", help="Project ID"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir", help="Local data directory"),
    sample_estate: bool = typer.Option(
        False, "--sample-estate", help="Preload the bundled sample estate for an instant first run"
    ),
    actor: str = typer.Option("Operator", "--actor", help="Named actor for Activity Log"),
) -> None:
    """Initialize a project (optionally with the bundled sample estate)."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        if sample_estate:
            cfg = materialize_sample_estate(proj.project_dir / "sample_catalogs")
            proj.save_config(cfg, actor=actor)
            out.print(f"[green]Initialized project '{proj.project_id}' with bundled sample estate.[/green]")
        else:
            out.print(f"[green]Initialized project '{proj.project_id}' at {proj.project_dir}[/green]")
        out.print(f"Ed25519 signing fingerprint: {proj.keypair.fingerprint}")
        out.print(f"ML-DSA-65 signing fingerprint: {proj.keypair.mldsa65_fingerprint}")
    finally:
        proj.close()


@app.command("scan")
def scan_cmd(
    project: str = typer.Option("default", "--project", "-p", help="Project ID"),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to estate YAML/JSON"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir", help="Local data directory"),
    output_dir: Path | None = typer.Option(None, "--output-dir", "-o", help="Export artifacts directory"),
    no_ai: bool = typer.Option(False, "--no-ai", help="Run in deterministic No-AI mode"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip pre-run AI cost confirmation prompt"),
    headless_unlock: bool = typer.Option(
        False,
        "--headless-unlock",
        help="Explicitly unlock local secrets store non-interactively via G1C_SECRETS_PASSPHRASE(_FILE)",
    ),
    actor: str = typer.Option("Operator", "--actor", help="Named actor for Activity Log"),
) -> None:
    """Run an end-to-end reconciliation scan."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        if headless_unlock and proj.secrets.store_path.exists():
            meta = proj.secrets.unlock_headless()
            proj.activity.record(
                "secrets_headless_unlock",
                actor,
                {"mode": meta.mode, "source": meta.source_description},
            )
        estate_cfg = load_estate_config(config) if config else None
        if estate_cfg is not None:
            proj.save_config(estate_cfg, actor=actor)
        active_cfg = estate_cfg or proj.load_config()
        if active_cfg is not None and active_cfg.ai.enabled and not no_ai:
            est = proj.estimate_ai_cost(active_cfg)
            out.print(
                f"Estimated AI scan cost: ${est.estimated_cost_usd:.6f} "
                f"(cap: ${est.max_cost_usd:.2f}, tokens: ~{est.estimated_input_tokens} in / "
                f"~{est.estimated_output_tokens} out, within_cap={est.within_cap})"
            )
            if not yes:
                if not typer.confirm("Proceed with AI-assisted scan?", default=True):
                    out.print("[yellow]Scan aborted by operator before AI execution.[/yellow]")
                    raise typer.Exit(0)
        result = proj.run_scan(config=estate_cfg, no_ai=no_ai, output_dir=output_dir)
        out.print(f"[bold green]Scan completed:[/bold green] {result.run_id}")
        out.print(f"Ed25519 fingerprint: {result.coverage.signature.key_fingerprint}")
        if result.coverage.signature.mldsa65_key_fingerprint:
            out.print(f"ML-DSA-65 fingerprint: {result.coverage.signature.mldsa65_key_fingerprint}")
        out.print(
            f"Concepts: {len(result.concepts)} | Conflicts: {len(result.conflicts)} | "
            f"Single-occurrence: {len(result.single_occurrence_findings)} | "
            f"Orphan tables: {len(result.orphan_datasets)} | Orphan columns: {len(result.orphan_fields)}"
        )
        for name, path in result.artifacts.items():
            out.print(f"  - {name}: {path}")
    finally:
        proj.close()


@app.command("rescan")
def rescan_cmd(
    project: str = typer.Option("default", "--project", "-p", help="Project ID"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir", help="Local data directory"),
    no_ai: bool = typer.Option(False, "--no-ai", help="Run in deterministic No-AI mode"),
    incremental: bool = typer.Option(
        True,
        "--incremental/--full",
        help="Skip re-extraction for systems whose catalogs have not changed",
    ),
) -> None:
    """Rescan a configured project and diff against the previous run."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        prev_runs = proj.graph.list_runs()
        prev_id = prev_runs[0]["run_id"] if prev_runs else None
        result = proj.run_scan(no_ai=no_ai, incremental=incremental)
        out.print(f"[bold green]Rescan completed:[/bold green] {result.run_id}")
        if prev_id:
            diff = proj.graph.diff_runs(prev_id, result.run_id)
            out.print(
                f"Diff vs {prev_id}: +{len(diff['concepts_added'])} / -{len(diff['concepts_removed'])} concepts, "
                f"+{len(diff['conflicts_added'])} / -{len(diff['conflicts_resolved'])} conflicts"
            )
    finally:
        proj.close()


@app.command("search")
def search_cmd(
    query: str = typer.Argument(..., help="Column, table, concept, or code-set term to search"),
    project: str = typer.Option("default", "--project", "-p", help="Project ID"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir", help="Local data directory"),
    kind: str | None = typer.Option(None, "--kind", help="Filter: concept | dataset | field | codeset"),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON results"),
) -> None:
    """Estate-wide search: where does this column, concept, or code set live across scanned systems."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        hits = proj.graph.search(query, kind=kind)
        if as_json:
            out.print_json(json.dumps(hits))
            return
        table = Table(title=f"Estate Search: '{query}' ({len(hits)} hit(s))")
        table.add_column("Kind")
        table.add_column("System")
        table.add_column("Name")
        table.add_column("Detail")
        for h in hits:
            table.add_row(h["kind"], h["system_id"], h["name"], h["detail"])
        out.print(table)
    finally:
        proj.close()


@app.command("export")
def export_cmd(
    project: str = typer.Option("default", "--project", "-p", help="Project ID"),
    run_id: str = typer.Option(..., "--run-id", help="Run ID to export"),
    output_dir: Path = typer.Option(..., "--output-dir", "-o", help="Destination directory"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir", help="Local data directory"),
) -> None:
    """Export standalone artifacts (dossier, cross-reference, decision queue, signed coverage)."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        exported = proj.export_run(run_id, output_dir)
        for name, path in exported.items():
            out.print(f"Exported {name} -> {path}")
    finally:
        proj.close()


@app.command("verify-statement")
def verify_statement_cmd(
    statement_path: Path = typer.Argument(..., help="Path to coverage_statement.json"),
    trusted_fingerprint: str | None = typer.Option(
        None, "--trusted-fingerprint", help="Expected Ed25519 or ML-DSA-65 key fingerprint"
    ),
) -> None:
    """Verify a dual-signed (Ed25519 + ML-DSA-65) or single-signed RFC 8785 JCS coverage statement."""
    res = verify_coverage_statement(statement_path, trusted_fingerprint=trusted_fingerprint)
    out.print(f"Valid: {res.valid}")
    out.print(f"Tamper-Evident OK: {res.tamper_evident_ok}")
    out.print(f"Signature Status: {res.signature_status}")
    out.print(f"Verified Algorithms: {', '.join(res.verified_algorithms) or 'none'}")
    out.print(f"Ed25519 Fingerprint: {res.fingerprint}")
    if res.mldsa65_fingerprint:
        out.print(f"ML-DSA-65 Fingerprint: {res.mldsa65_fingerprint}")
    out.print(f"Reason: {res.reason}")
    if not res.valid:
        raise typer.Exit(1)


@app.command("export-build-pack")
def export_build_pack_cmd(
    project: str = typer.Option("default", "--project", "-p", help="Project ID"),
    run_id: str | None = typer.Option(None, "--run-id", help="Completed Run ID (defaults to latest)"),
    output: Path = typer.Option(..., "--output", "-o", help="Destination folder or .zip path"),
    actor: str = typer.Option(..., "--actor", help="Named human exporter (recorded in manifest & Activity Log)"),
    as_zip: bool = typer.Option(False, "--zip", help="Write the build pack as a .zip bundle"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir", help="Local data directory"),
) -> None:
    """Export an Ontology Build Pack from decided concepts for a completed run."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        rid = run_id or (proj.graph.list_runs()[0]["run_id"] if proj.graph.list_runs() else None)
        if not rid:
            out.print("[red]No runs found for project.[/red]")
            raise typer.Exit(1)
        res = proj.export_build_pack(rid, output, actor=actor, as_zip=as_zip or output.suffix.lower() == ".zip")
        out.print(f"[bold green]Exported Ontology Build Pack:[/bold green] {res.output_path}")
        out.print(f"Manifest SHA-256: {res.manifest_sha256}")
        out.print(
            f"Decided: {res.decided_objects} objects, {res.decided_properties} properties, "
            f"{res.decided_links} links | Candidates: {res.candidate_concepts} concepts, "
            f"{res.candidate_links} links"
        )
        out.print(f"Renderings: {', '.join(res.renderings)}")
    finally:
        proj.close()


@app.command("verify-build-pack")
def verify_build_pack_cmd(
    pack_path: Path = typer.Argument(..., help="Path to Ontology Build Pack folder or .zip"),
    trusted_fingerprint: str | None = typer.Option(
        None, "--trusted-fingerprint", help="Expected Ed25519 or ML-DSA-65 key fingerprint"
    ),
) -> None:
    """Verify an Ontology Build Pack's dual-signed (Ed25519 + ML-DSA-65) manifest and every file hash."""
    res = verify_build_pack(pack_path, trusted_fingerprint=trusted_fingerprint)
    out.print(f"Valid: {res.valid}")
    out.print(f"Signature Valid: {res.signature_valid}")
    out.print(f"Signature Status: {res.signature_status}")
    out.print(f"Verified Algorithms: {', '.join(res.verified_algorithms) or 'none'}")
    out.print(f"Ed25519 Fingerprint: {res.fingerprint}")
    if res.mldsa65_fingerprint:
        out.print(f"ML-DSA-65 Fingerprint: {res.mldsa65_fingerprint}")
    out.print(f"Files Verified: {res.files_verified}")
    out.print(f"Reason: {res.reason}")
    if not res.valid:
        raise typer.Exit(1)


@app.command("activity")
def activity_cmd(
    project: str = typer.Option("default", "--project", "-p", help="Project ID"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir", help="Local data directory"),
) -> None:
    """Display the project's consequential-action Activity Log."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        table = Table(title=f"Activity Log ({proj.project_id})")
        table.add_column("Timestamp (UTC)")
        table.add_column("Actor")
        table.add_column("Action")
        table.add_column("Details")
        for entry in proj.graph.list_activity():
            table.add_row(entry.timestamp, entry.actor, entry.action, json.dumps(entry.details))
        out.print(table)
    finally:
        proj.close()


@app.command("decide")
def decide_cmd(
    conflict_id: str = typer.Argument(..., help="Conflict ID from decision queue"),
    verdict: str = typer.Argument(..., help="SAME_CONCEPT or DIFFERENT_CONCEPT"),
    decider: str = typer.Option(..., "--decider", help="Named human decider (required)"),
    rationale: str = typer.Option("", "--rationale", help="One-line decision rationale"),
    project: str = typer.Option("default", "--project", "-p"),
    run_id: str | None = typer.Option(None, "--run-id"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir"),
) -> None:
    """Record an attributed first-class Decision Record from the CLI."""
    from g1_concordance.models import DecisionVerdict

    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        rid = run_id or (proj.graph.list_runs()[0]["run_id"] if proj.graph.list_runs() else None)
        if not rid:
            out.print("[red]No runs found for project.[/red]")
            raise typer.Exit(1)
        cfl = next((c for c in proj.graph.get_conflicts(rid) if c.conflict_id == conflict_id), None)
        if cfl is None:
            out.print(f"[red]Conflict '{conflict_id}' not found in run '{rid}'.[/red]")
            raise typer.Exit(1)
        recs = proj.decisions.record_conflict_decision(
            cfl, verdict=DecisionVerdict(verdict), decider_name=decider, rationale=rationale
        )
        out.print(f"[green]Recorded {len(recs)} attributed decision(s) by {decider}.[/green]")
    finally:
        proj.close()


@app.command("project-export")
def project_export_cmd(
    bundle_path: Path = typer.Argument(..., help="Output path for portable .g1c.json bundle"),
    project: str = typer.Option("default", "--project", "-p"),
    actor: str = typer.Option("Operator", "--actor"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir"),
) -> None:
    """Export a portable project bundle (graph, decisions, config — NEVER credentials)."""
    from g1_concordance.project_bundle import export_project_bundle

    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        dest = export_project_bundle(proj, bundle_path, actor=actor)
        out.print(f"[green]Exported portable project bundle (zero credentials) -> {dest}[/green]")
    finally:
        proj.close()


@app.command("project-import")
def project_import_cmd(
    bundle_path: Path = typer.Argument(..., help="Path to portable .g1c.json bundle"),
    project: str | None = typer.Option(None, "--project", "-p", help="Optional target project ID"),
    actor: str = typer.Option("Operator", "--actor"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir"),
) -> None:
    """Import a portable project bundle into a fresh install intact."""
    from g1_concordance.project_bundle import import_project_bundle

    client = Concordance(data_dir)
    proj = import_project_bundle(client, bundle_path, actor=actor, target_project_id=project)
    try:
        out.print(f"[green]Imported project '{proj.project_id}' intact.[/green]")
    finally:
        proj.close()


@app.command("retrain")
def retrain_cmd(
    actor: str = typer.Option(..., "--actor", help="Named human actor (required)"),
    project: str = typer.Option("default", "--project", "-p"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir"),
) -> None:
    """Deliberately retrain per-estate scorer weights from attributed human decisions."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        rep = proj.retrain_scorer(actor=actor)
        out.print(
            f"[green]Retrained scorer v{rep.version} on {rep.sample_count} decision(s) "
            f"(precision={rep.training_precision}, recall={rep.training_recall}).[/green]"
        )
    finally:
        proj.close()


@app.command("console")
def console_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address (localhost recommended)"),
    port: int = typer.Option(8765, "--port", help="Port to serve the local Setup Console"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir", help="Local data directory"),
    reset_auth: bool = typer.Option(
        False,
        "--reset-auth",
        help="Reset local console password/access token so First-Run Setup runs again",
    ),
) -> None:
    """Launch the local Setup & Review Console web interface."""
    from g1_concordance.console import create_app

    auth_file = data_dir.resolve() / "console_auth.json"
    if reset_auth and auth_file.exists():
        auth_file.unlink()
        out.print("[yellow]Local console auth reset. Create a new password on next visit.[/yellow]")
    if not auth_file.exists():
        out.print(
            "[cyan]First run detected: open the URL below to create your own local console "
            "password (or click 'Generate Token').[/cyan]"
        )
    out.print(f"Starting G1 Concordance Console at http://{host}:{port}")
    uvicorn.run(create_app(data_dir), host=host, port=port, log_level="info")


@secrets_app.command("list")
def secrets_list_cmd(
    project: str = typer.Option("default", "--project", "-p"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir"),
    passphrase: str = typer.Option(..., "--passphrase", prompt=True, hide_input=True),
) -> None:
    """List configured secret names (write-only; values are never printed)."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        proj.secrets.unlock(passphrase)
        out.print_json(json.dumps(proj.secrets.list_keys()))
    finally:
        proj.close()


@secrets_app.command("set")
def secrets_set_cmd(
    name: str = typer.Argument(..., help="Secret name"),
    project: str = typer.Option("default", "--project", "-p"),
    data_dir: Path = typer.Option(Path(".concordance"), "--data-dir"),
    passphrase: str = typer.Option(..., "--passphrase", prompt=True, hide_input=True),
    value: str = typer.Option(..., "--value", prompt=True, hide_input=True),
    actor: str = typer.Option("Operator", "--actor"),
) -> None:
    """Store an encrypted secret in the project's local secrets store."""
    client = Concordance(data_dir)
    proj = client.open_project(project)
    try:
        proj.secrets.unlock(passphrase)
        proj.secrets.set_secret(name, value)
        proj.activity.record("secret_updated", actor, {"secret_name": name, "configured": True})
        out.print(f"[green]Stored encrypted secret '{name}' (configured: true).[/green]")
    finally:
        proj.close()


def main() -> None:
    app()


if __name__ == "__main__":
    main()
