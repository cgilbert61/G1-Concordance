<p align="center">
  <img src="assets/g1_logo.png" alt="G1 Logo" width="110" />
</p>

# G1 Concordance — by G1163RT Security Labs

[![CI](https://github.com/G1163RT-Security-Labs/G1-Concordance/actions/workflows/ci.yml/badge.svg)](https://github.com/G1163RT-Security-Labs/G1-Concordance/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-informational.svg)](pyproject.toml)
[![Signing](https://img.shields.io/badge/signing-dual--signed%20(Ed25519%20%2B%20ML--DSA--65)-success.svg)](SECURITY.md)
[![Scale Verified](https://img.shields.io/badge/No--AI%20synthetic%20scale-50k%20tables%20%2F%202M%20cols%20in%2020.4s-success.svg)](benchmarks/scale_benchmark.py)
[![Community Profile](https://img.shields.io/badge/community%20standards-100%25%20green-success.svg)](CONTRIBUTING.md)

**Enterprise Reconciliation Scanner (`v0.1.0`) — G1163RT Security Labs.**

G1 Concordance scans the metadata of an enterprise's declared systems, reconciles where the same concept is defined differently across them, and produces structured evidence and a blast-radius-ordered decision queue for named humans to settle conflicts. It is an **evidence machine**, not a generator.

> **Claims Discipline — What G1 Concordance Does NOT Do**
> - **Does not read business records by default** (metadata catalogs only; read-only verified via catalog privileges, never trial writes).
> - **Does not merge or cleanse data** (that is MDM, downstream of human decisions).
> - **Does not generate an ontology** (Concordance **exports an ontology build pack from decided concepts** — static files for downstream ontology teams to review and load; it never generates or auto-pushes an ontology).
> - **Does not issue a readiness score** (concept scores are evidence-bearing match scores, not grades of the enterprise).
> - **Does not scan undeclared systems** (declared scope only; run Concordance inside the network boundary of the estate it scans).
> - **Tamper-evident dual-signed statements**: Coverage statements and Ontology Build Pack manifests are **dual-signed (Ed25519 + ML-DSA-65)** over RFC 8785 (JCS) canonical JSON with both public keys embedded. Verification proves a document is **tamper-evident** against those keys, and **identity-authenticated** only for a verifier who already trusts the fingerprint. Pre-change Ed25519-only documents remain verifiable as `single-signed`.

---

## Core Architecture

1. **Discovery, Dialects, SaaS & Catalog Ingest (`src/g1_concordance/discovery/`, `extraction/`)** — Declared-config, cloud control-plane (AWS/GCP/Azure), and declared-CIDR port fingerprinting; streaming catalog packs for PostgreSQL, MySQL, SQL Server, Oracle, Snowflake, BigQuery, and Databricks with catalog-only read-only enforcement (zero trial writes); SaaS describe connectors (Salesforce, ServiceNow, SAP SQL+RFC, Workday, NetSuite); existing-catalog ingest (Purview, Collibra); and thin DataHub / OpenMetadata adapters.
2. **Behavior Layer, Profiling Sketches, Sanitization & Normalization (`behavior/`, `profiling/`, `sanitization/`, `normalization/`)** — Query-history & ETL join parsing with retention windows recorded in the coverage statement; per-system opt-in in-DB MinHash profiling sketches wired for PostgreSQL and synthetic catalogs (records never move); free-text-only PII/credential redaction across datasets, fields, constraints, and code sets (never mutates structural identifiers); stable DataHub/OpenMetadata-aligned URNs, two-tier Entity/Attribute model, and configurable boilerplate pattern classes.
3. **Matching, Cohesion Clustering, Conflicts & Retraining (`matching/`, `decisions/`)** — Vectorized blocking, deterministic pairwise scoring (name, type, key, context, join graph, embeddings, value overlap), **cohesion-enforced clustering** (strictly no naive connected components), mechanical conflicts, blast-radius ranking, attributed Decision Records, per-owner Decision Packets with `DECISION_COLLISION` handling, and explicit logged per-estate scorer retraining.
4. **Pluggable 5-Job AI Layer (`ai/`)** — All 5 jobs wired (abbreviation expansion, embeddings, stored-procedure reading, definition drafting, conflict-question drafting) behind `AIProviderAdapter` with Google Gemini reference adapter on deduplicated vocabulary, deterministic byte-for-byte **No-AI mode**, enforced explicit provider-terms acknowledgement fence, pre-run cost estimation, hard pre-call `max_cost_usd` cap, local AI audit log, and result caching.
5. **Versioned Outputs, Ontology Build Pack, Security, Portability & Console GUI (`outputs/`, `security/`, `activity/`, `console/`, `project_bundle.py`, `cli.py`, `sdk.py`)** — HTML + pure-Python ReportLab PDF dossier (with Named Orphan Report and Single-Occurrence Watchlist labeled `present-once / drift-cannot-be-assessed`), versioned (`1.0.0`) JSON/CSV cross-reference, decision queue & single-occurrence reports, **dual-signed (Ed25519 + ML-DSA-65)** RFC 8785 JCS coverage statement (+ PDF) and **decided-only Ontology Build Pack** (canonical Foundry-reference field shape plus static renderings rendered in the vocabulary of Microsoft Fabric IQ and Databricks Unity Catalog / Genie), AES-256-GCM encrypted local secrets store, Activity Log, portable project export/import (never credentials), estate-wide search, catalog-fingerprint incremental rescan (PostgreSQL and synthetic catalogs), Python SDK, CLI, and authenticated localhost Setup & Review Console GUI.

---

## Repository Layout

- `src/g1_concordance/` — Single Python codebase (engine, SDK, CLI, local Setup Console GUI, Postgres & synthetic dialect packs, Gemini adapter, pure-Python ReportLab PDF renderer, bundled sample estate)
- `schemas/` — Versioned Draft 2020-12 JSON Schemas (`estate_config.v1.json`, `cross_reference.v1.json`, `decision_queue.v1.json`, `coverage_statement.v1.json`, `ontology_build_pack_manifest.v1.json`) + `schemas/CHANGELOG.md`
- `tests/` — Unit tests (`tests/unit/`), live containerized PostgreSQL integration tests (`tests/integration/`), and Ground-Truth Precision/Recall + No-AI Determinism harness (`tests/ground_truth/`)
- `benchmarks/` — 50,000-table / 2,000,000-column No-AI scale acceptance benchmark (`scale_benchmark.py`)
- `examples/` — Placeholder estate config (`estate.example.yaml`), bulk CSV template (`systems.example.csv`), and reproducible end-to-end demo (`run_demo.py`)
- `docs/` — [Dialect Support Matrix](docs/support-matrix.md), [SDK & Plugins Guide](docs/sdk.md), [CLI Reference](docs/cli.md), [Security & Deployment Architecture](docs/security.md)
- `scripts/` — Isolated wheel verifier (`verify_wheel.py`)
- `.github/` — CI workflow (Gitleaks, Ruff, Python 3.10–3.13 unit + ground-truth harness, live PostgreSQL 15 & 16 fixture tests, wheel & Docker build) and Release workflow (CycloneDX SBOM + signed artifacts)
- **Community & Governance** — [LICENSE](LICENSE), [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), [SECURITY.md](SECURITY.md), [CHANGELOG.md](CHANGELOG.md)

---

## Quickstart (Two Doors, One Codebase)

### Door 1 — Python Package (CLI, SDK & Local Setup Console)

```bash
python -m venv .venv
# Windows: .venv\Scripts\pip install -e ".[dev]"
# Linux/macOS: .venv/bin/pip install -e ".[dev]"

# Verify installation
g1-concordance --check-mode

# Run an instant first scan against the bundled sample estate (No-AI deterministic mode)
g1-concordance init --project demo --sample-estate --actor "Alex Rivera"
g1-concordance scan --project demo --no-ai --output-dir ./demo_out
g1-concordance verify-statement ./demo_out/coverage_statement.json

# Export & verify a decided-only Ontology Build Pack from a completed run
g1-concordance export-build-pack --project demo --output ./demo_build_pack.zip --actor "Alex Rivera" --zip
g1-concordance verify-build-pack ./demo_build_pack.zip

# Launch the authenticated localhost Setup Console GUI (http://127.0.0.1:8765)
g1-concordance console
```

### Door 2 — Docker Image & Compose

```bash
# Core Setup Console container (localhost:8765, persistent /data volume)
docker compose --profile core up --build

# Demo stack (Setup Console + local PostgreSQL 16 demo database on 127.0.0.1:5439)
docker compose --profile demo up --build
```

---

## Local Setup & Review Console GUI

The local Console runs on `127.0.0.1:8765` (offline-capable, Light Mode, zero external CDN requests, protected by a local access token/password set on first run):
- **Estate Home View**: At-a-glance systems scanned, concepts found, conflicts open vs. decided, single-occurrence watchlist count, coverage %, and one-click **Load Sample Estate**.
- **Guided Setup Wizard**: Declare scope & environment → add systems individually or **bulk-import from CSV/YAML** with live connection & catalog-only read-only checks → optionally configure Google Gemini (with explicit **Provider-Terms Warning** & acknowledgement checkbox, model dropdown, write-only API key, pre-run cost estimate, and hard per-scan cost cap) → launch scan.
- **Run Control & Coverage-First Gate**: Live staged progress (SSE), cancel / rerun controls, run history, **Signed Coverage Statement presented before results**, standalone artifact downloads (including Single-Occurrence Watchlist), and one-click **Export Build Pack (.zip)**.
- **Review Console**: Concepts list + interactive offline **SVG Concept Graph**, blast-radius Conflict Triage with side-by-side definitions, named-decider **Decision Records** (anonymous rejected), **Bulk Decisions**, per-owner **Decision Packets** with `DECISION_COLLISION` handling, **Estate-Wide Search**, **Portable Project Bundle** export/import (never credentials), and explicit logged **Per-Estate Scorer Retraining**.
- **Governance & Security**: Append-only Activity Log, AI Audit Log, and local **dual-signing (Ed25519 + ML-DSA-65)** key fingerprints & rotation.

---

## Empirical Scale Benchmark (Synthetic-Fixture Result — Phase 1 Acceptance)

Measured on a **synthetic fixture** via `python benchmarks/scale_benchmark.py --tables 50000 --columns 2000000 --no-ai` in deterministic No-AI mode on embedded DuckDB (synthetic-fixture result, not a live production database benchmark):

| Metric | Empirical Result |
| :--- | :--- |
| Tables / Columns Processed | **50,000 tables / 2,000,000 columns** |
| Boilerplate Excluded / Business Matched | 150,000 boilerplate / 1,850,000 business columns |
| Attribute Candidate Pairs / Concepts / Conflicts | 3,700,000 pairs / 370,000 concepts / 10,000 conflicts |
| Normalization + Matching + Conflict Engine Time | **2.787 s** |
| End-to-End (incl. 2M-row synthetic DuckDB ingest) | **20.389 s** (**98,092 columns/sec**) |

---

## Third-Party Open Source Software

| Package | Upstream License | Primary Role |
| :--- | :--- | :--- |
| `duckdb` | MIT | Embedded columnar graph store & scale matching engine |
| `pydantic` | MIT | Typed domain models & config validation |
| `psycopg` | LGPL-3.0 | Native PostgreSQL v3 streaming catalog driver |
| `cryptography` | Apache-2.0 / BSD | Ed25519 signing, AES-256-GCM secrets store, Scrypt KDF |
| `dilithium-py` | MIT | ML-DSA-65 (FIPS 204) dual-signing over RFC 8785 JCS |
| `reportlab` | BSD | Pure-Python PDF generation (Dossier & Coverage Statement) |
| `fastapi` / `uvicorn` | MIT / BSD | Local Setup Console web server & SSE progress |
| `jinja2` | BSD | Self-contained HTML Reconciliation Dossier rendering |
| `typer` / `rich` | MIT | CLI framework & terminal output |
| `jsonschema` | MIT | Draft 2020-12 output contract validation |
| `httpx` | BSD | Proxy-aware HTTPS client for AI provider adapters |
| `pyyaml` / `keyring` | MIT | YAML config I/O & optional OS keyring integration |

---

## License

G1 Concordance is licensed under the **Apache License 2.0**, provided **as-is** with no commercial support framing — see [LICENSE](LICENSE).

---

G1163RT Security Labs · ops@g1163rt.ai
