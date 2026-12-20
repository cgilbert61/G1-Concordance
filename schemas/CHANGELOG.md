# Schema Changelog

All output and configuration JSON Schemas in G1 Concordance are versioned from day one (`Draft 2020-12`).

## [1.1.0] - 2026-12-19

### Changed
- `coverage_statement.v1.json` — Added dual-signing (`Ed25519+ML-DSA-65`) fields (`mldsa65_key_fingerprint`, `mldsa65_public_key_b64`, `mldsa65_signature_b64`) and bumped envelope `schema_version` to `1.1.0` while preserving backward verification for `1.0.0` Ed25519-only envelopes.
- `ontology_build_pack_manifest.v1.json` — Added dual-signing (`Ed25519+ML-DSA-65`) fields and bumped manifest envelope `schema_version` to `1.1.0` while preserving backward verification for `1.0.0` Ed25519-only envelopes.

## [1.0.0] - 2026-12-19

### Added
- `estate_config.v1.json` — Declared estate configuration contract.
- `cross_reference.v1.json` — Versioned concept-to-table/column cross-reference contract.
- `decision_queue.v1.json` — Versioned conflict decision queue ordered by blast radius.
- `coverage_statement.v1.json` — RFC 8785 (JCS) + Ed25519 signed coverage statement envelope.
- `ontology_build_pack_manifest.v1.json` — RFC 8785 (JCS) + Ed25519 signed Ontology Build Pack manifest envelope (covering canonical files and vocabulary renderings).
