# Deployment & Security Architecture

## Deployment Rule

**Run G1 Concordance inside the network boundary of the estate it scans.**
Nothing is hosted, nothing phones home, and the Setup Console binds to `127.0.0.1` by default with zero external CDN requests.

## Read-Only Enforcement (Mechanism, Not a Promise)

- PostgreSQL connections execute with `default_transaction_read_only=on`.
- Before extraction, Concordance inspects `pg_catalog.pg_roles`, `has_schema_privilege`, and `has_table_privilege` across declared in-scope schemas only.
- Trial writes (rolled back or otherwise) are strictly forbidden.
- An account with write privileges inside in-scope schemas is refused and recorded in the coverage statement unless a named human configures an explicit `read_only_override` (recorded in both the coverage statement and the Activity Log).

## Secrets & Credentials

- Target-system credentials and provider API keys live in the AES-256-GCM encrypted local secrets store (`secrets.enc`) unlocked by master passphrase or OS keyring, or are resolved at runtime via `env:VAR` / `file:/path`.
- **Headless runs**: Scheduled CLI and container runs may opt into `--headless-unlock` (`G1C_SECRETS_PASSPHRASE` or `G1C_SECRETS_PASSPHRASE_FILE`). Headless unlock is weaker than an interactive passphrase and is recorded as an explicit operator choice in the Activity Log.
- Credentials are never written to logs, output artifacts, graph exports, or coverage statements.

## Cryptographic Dual-Signing (Ed25519 + ML-DSA-65) & Key Storage

- Coverage statements and Ontology Build Pack manifests share a single signing and verification path (`sign_canonical_payload` / `verify_canonical_envelope` in `src/g1_concordance/security/signing.py`) and are **dual-signed (Ed25519 + ML-DSA-65)** over the exact same **RFC 8785 (JCS)** canonical JSON bytes (ML-DSA-65 per FIPS 204 via `dilithium-py`).
- Each signed envelope embeds both public keys and SHA-256 fingerprints (`key_fingerprint` for Ed25519 and `mldsa65_key_fingerprint` for ML-DSA-65) so verification survives rotation and re-installation.
- **Verification semantics**:
  - Verification reports `dual-signed (Ed25519 + ML-DSA-65)` **only** when both Ed25519 and ML-DSA-65 signatures verify over the canonical JCS bytes.
  - Pre-change Ed25519-only envelopes (`schema_version: "1.0.0"`, `algorithm: "Ed25519"`) remain verifiable and are reported as `single-signed`.
  - A dual-signed envelope whose ML-DSA-65 signature is missing or invalid fails dual verification and reports as `single-signed` (listing which signatures verified).
- **Claims discipline**: An embedded public key makes a document **tamper-evident** (verifies against that key) and **identity-authenticated** only for a verifier who already trusts the fingerprint.
- **Signing Private Key Storage**:
  - Both the active Ed25519 private key (`active_ed25519.key`) and the active ML-DSA-65 private key (`active_mldsa65.key`) are stored in the project-local `projects/<project_id>/keys/` directory (not inside `secrets.enc`).
  - Keeping signing keys in `keys/` allows automated/headless scans and coverage statements to be signed without requiring an interactive secrets-store passphrase unlock, while still remaining completely excluded from portable project bundles (`project-export`) and all scan outputs.
  - **OS & filesystem protection**: On POSIX hosts/containers, private key files are written with owner-only `0600` permissions; on Windows hosts, protect the `.concordance/` directory with user-scoped NTFS ACLs and host disk encryption (BitLocker / FileVault / LUKS). Rotate keys via `rotate_signing_key` / Console **Signing Identity & Security** if a host is compromised.

## RFC 8785 (JCS) Canonicalization Notes

- Object keys are sorted by UTF-16BE code units per RFC 8785 §3.2.3; NaN and Infinity are rejected.
- Numbers use Python's shortest round-trip IEEE-754 decimal representation (`repr()`) with integer formatting for exact integer floats below `1e21` and normalized scientific notation (`e+`/`e-` without leading zero on single-digit exponents), matching RFC 8785 §3.2.2.3 across the covered test vectors.

---
G1163RT Security Labs · ops@g1163rt.ai
