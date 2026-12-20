# CLI Reference (`g1-concordance`)

Console actions are also CLI commands so scans belong in schedules and pipelines, not only in browsers.

## Global Options

- `--check-mode` — Print package version, registered dialect packs, PDF backend, and signing specification without modifying state.

## Commands

| Command | Purpose | Example |
| :--- | :--- | :--- |
| `init` | Initialize a project (optionally loading the bundled sample estate) | `g1-concordance init --project acme --sample-estate --actor "Alex Rivera"` |
| `scan` | Execute a full reconciliation scan | `g1-concordance scan --project acme --config estate.yaml --no-ai` |
| `rescan` | Rescan a configured project and report concept/conflict diffs vs. prior run | `g1-concordance rescan --project acme --no-ai` |
| `export` | Export standalone versioned artifacts for a completed run | `g1-concordance export --project acme --run-id run_... --output-dir ./out` |
| `export-build-pack` | Export a signed, decided-only Ontology Build Pack (folder or `.zip`, with static renderings in the vocabulary of Microsoft Fabric IQ and Databricks) | `g1-concordance export-build-pack --project acme --run-id run_... --output ./pack.zip --actor "Alex Rivera" --zip` |
| `verify-build-pack` | Verify an Ontology Build Pack's Ed25519 + RFC 8785 (JCS) manifest signature and every file SHA-256 hash | `g1-concordance verify-build-pack ./pack.zip --trusted-fingerprint <sha256>` |
| `verify-statement` | Verify an Ed25519 + RFC 8785 (JCS) signed coverage statement | `g1-concordance verify-statement ./out/coverage_statement.json --trusted-fingerprint <sha256>` |
| `console` | Launch the authenticated localhost Setup Console GUI | `g1-concordance console --host 127.0.0.1 --port 8765` |
| `activity` | Print the project's consequential-action Activity Log | `g1-concordance activity --project acme` |
| `secrets set` / `list` | Manage encrypted local target-system credentials (write-only listing) | `g1-concordance secrets set erp_pw --project acme` |

## Headless Scheduled Runs

For cron/CI/container runs where no human is present to enter a passphrase, pass `--headless-unlock` and supply `G1C_SECRETS_PASSPHRASE` or `G1C_SECRETS_PASSPHRASE_FILE`. Every headless unlock is recorded explicitly in the project's Activity Log.

---
G1163RT Security Labs · ops@g1163rt.ai
