# Changelog

All notable changes to **G1 Concordance** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-19

### Added — Dual-Signing (Ed25519 + ML-DSA-65) & Hardening
- **Dual-signing (Ed25519 + ML-DSA-65 / FIPS 204)** via `dilithium-py` over the single shared RFC 8785 (JCS) signing path (`sign_canonical_payload` / `verify_canonical_envelope`), covering both Coverage Statements and Ontology Build Pack manifests (`schema_version: "1.1.0"`). Verification reports `dual-signed (Ed25519 + ML-DSA-65)` only when both signatures verify; pre-change Ed25519-only envelopes remain verifiable as `single-signed`.
- **Single-Occurrence Watchlist (§9)**: Emits `single_occurrence.json` / `single_occurrence.csv` and HTML/PDF dossier sections listing every table name and non-boilerplate column token occurring once in the scanned estate (`present-once / drift-cannot-be-assessed`), surfaced on Estate Home.
- **Enforced Provider-Terms Fence**: Removed Console auto-acknowledgement; AI execution is blocked unless an explicit named, timestamped, provider-matched acknowledgement is recorded.
- **End-to-End AI Cost Controls**: Wired pre-run `estimate_scan_cost` confirmation in CLI and Console, and upgraded `AIController._budget_allows` to a hard pre-call cap across all 5 AI jobs.
- **Live PostgreSQL Profiling & Catalog Fingerprinting**: Wired `compute_postgres_profile_sketches` and `pg_catalog` fingerprinting into `PostgresDialectPack` and `Project.run_scan` for live PostgreSQL profiling and incremental rescan (other dialects run full catalog extraction).
- **Code-Set Sanitization & Boilerplate Pattern Classes**: Routed `batch.codesets` through `MetadataSanitizer` with event logging; added configurable boilerplate suffix/exact classes (`_at`, `_ts`, `_timestamp`, `_seq`, `timestamp`).

### Added — Ontology Build Pack
- Shared Ed25519 + RFC 8785 (JCS) canonical signing and verification path (`sign_canonical_payload`, `verify_canonical_envelope`) used by both Coverage Statements and Ontology Build Pack manifests.
- Decided-only Ontology Build Pack export (`Project.export_build_pack`, `g1-concordance export-build-pack`, Console `POST /api/projects/{id}/runs/{run_id}/build-pack` and **Export Build Pack** button): exports `objects.json`, `properties.json`, `links.json`, `candidates.json`, `decisions.json`, offline Light Mode `mapping_workbook.csv` / `mapping_workbook.html`, and Ed25519 + JCS signed `manifest.json` strictly from stored DuckDB run data (zero rescanning, zero extractor calls).
- Pluggable `BuildPackRenderer` interface with two bundled static renderings: `renderings/microsoft-fabric-iq/` (rendered in the vocabulary of Microsoft Fabric IQ) and `renderings/databricks/` (rendered in the vocabulary of Databricks Unity Catalog and Genie metrics).
- Standalone `verify_build_pack` / `g1-concordance verify-build-pack` verifying the manifest signature and every canonical and rendering file SHA-256 hash, plus Draft 2020-12 schema `schemas/ontology_build_pack_manifest.v1.json`.

### Added — Phase 1 (Core Reconciliation Engine, Setup Console & Verification)
- Project-scoped embedded DuckDB `GraphStore` with transactional versioned schema migrations (`v0001`, `v0002`) and DataHub/OpenMetadata-aligned URN model.
- Declared-config discovery (`YAML`/`JSON`, dbt `profiles.yml`, connection strings, CSV bulk import) with explicit `environment` and `logical_system` copy detection.
- Streaming PostgreSQL dialect pack with catalog-only read-only enforcement (zero trial writes) and per-system failure isolation.
- Free-text-only PII/credential sanitization (never mutating structural identifiers) with redaction event logging.
- Canonical type normalization, two-tier Entity/Attribute concept model, boilerplate exclusion, vectorized blocking, cohesion-enforced clustering (forbidding naive connected components), mechanical conflicts, and structural blast radius.
- Narrow 5-job AI provider interface with Google Gemini reference adapter (jobs 1, 4, 5), deterministic byte-for-byte No-AI mode, AI audit log, provider-terms warning, result cache, and per-scan cost cap.
- Versioned (`1.0.0`) HTML + pure-Python ReportLab PDF reconciliation dossier (with Named Orphan Report), JSON/CSV cross-reference & decision queue, and RFC 8785 (JCS) + Ed25519 signed coverage statement (+ PDF).
- Local AES-256-GCM encrypted secrets store (passphrase, OS keyring, logged headless unlock), console access control, append-only Activity Log, Python SDK, CLI, bundled sample estate, Setup Console GUI, PyPI wheel, Docker image + Compose, and 50k-table / 2M-column No-AI scale benchmark.

### Added — Phase 2 (Behavior Layer, AI Jobs 2 & 3, Search, Incremental Rescan, Cloud/Network Discovery & 6 Dialects)
- SQL query-history and ETL join-edge parser (`OBSERVED_JOIN`) with per-system retention windows recorded in the Coverage Statement and blast-radius re-weighting.
- AI jobs 2 (`compute_embeddings`) and 3 (`analyze_stored_procedure`) wired into the Gemini reference adapter and `AIController` (sanitized, cached, audited).
- Estate-wide `g1-concordance search` CLI & SDK query across datasets, fields, concepts, and code sets.
- Incremental rescan reusing unchanged system catalogs via catalog fingerprints.
- Declared cloud control-plane discovery (AWS RDS, GCP Cloud SQL, Azure SQL) and declared-CIDR-only network port fingerprinting (refusing out-of-range targets).
- Six additional database dialect packs: MySQL (with live MySQL 8.0 Docker CI fixture), SQL Server, Oracle, Snowflake, BigQuery, and Databricks.

### Added — Phase 3 (SaaS Describe Connectors, Existing-Catalog Ingest & DataHub/OpenMetadata Adapters)
- SaaS metadata describe connectors: Salesforce, ServiceNow, SAP (dual-mode SQL `DD02L`/`DD03L` + RFC `DDIF_FIELDINFO_GET`), Workday, and NetSuite.
- Existing-catalog ingest adapters: Microsoft Purview (Apache Atlas API) and Collibra REST API.
- Thin DataHub (MCE/MCP) and OpenMetadata (`Table` / `Column` / lineage) ingest adapters translating directly into Concordance's URN model.

### Added — Phase 4 (Profiling Sketches, Review Console GUI, Decision Packets, Portability & Scorer Retraining)
- Per-system opt-in in-database profiling sketches (aggregates + keyed-hash MinHash overlap; records never move; recorded in Coverage Statement).
- Full Review Console GUI: Concepts + offline SVG Concept Graph view, blast-radius Conflicts triage with side-by-side definitions, attributed first-class Decision Records (anonymous rejected), bulk decisions, per-owner Decision Packets with `DECISION_COLLISION` detection, Estate Search, Coverage & Drift view.
- Portable project bundle export/import (graph, decisions, config — never credentials or private keys).
- Explicit, logged per-estate scorer retraining from attributed human decisions with separate precision/recall evaluation.

---
G1163RT Security Labs · ops@g1163rt.ai
