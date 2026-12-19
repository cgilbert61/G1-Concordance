# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in **G1 Concordance**, please report it responsibly to **ops@g1163rt.ai** (or **security@g1163rt.ai**). Do not open a public GitHub issue for undisclosed security vulnerabilities.

Please include:
- Affected version(s)
- Reproduction steps or proof of concept
- Potential impact assessment

## Handling Scanner Outputs

G1 Concordance produces an architectural map of an enterprise estate—including schema inventories, conflict queues, orphan reports, and signed coverage statements. **Treat all outputs as sensitive documents** and store/distribute them according to your organization's data classification controls.

## Cryptographic Claims Discipline

Signed coverage statements use **Ed25519** over **RFC 8785 (JCS)** canonical JSON with an embedded public key and key fingerprint:
- Verification proves the statement is **tamper-evident** against the embedded public key.
- It provides **identity authentication** only for a verifier who already trusts the recorded key fingerprint.

## Secret Hygiene

- Never commit API keys, database passwords, tokens, or signing keys to version control.
- Target-system credentials live in the local encrypted secrets store (or runtime environment / external secrets manager references) and are never written to logs, outputs, graph exports, or coverage statements.
- A credential committed to the repository is treated as a stop-the-line defect: remove it, rotate it immediately, and invalidate affected artifacts.

## Supported Versions

G1 Concordance is provided **as-is** under the Apache License 2.0 with no commercial support framing. Security fixes are applied to the latest minor release on the `main` branch.

---
G1163RT Security Labs · ops@g1163rt.ai
