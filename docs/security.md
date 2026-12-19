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

## Cryptographic Coverage Statements

- Signed with a local per-project **Ed25519** keypair over **RFC 8785 (JCS)** canonical JSON.
- Each signed statement embeds its public key and SHA-256 fingerprint so verification survives rotation and re-installation.
- **Claims discipline**: An embedded public key makes a statement **tamper-evident** (verifies against that key) and **identity-authenticated** only for a verifier who already trusts the fingerprint.

---
G1163RT Security Labs · ops@g1163rt.ai
