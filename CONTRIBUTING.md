# Contributing to G1 Concordance

Thank you for your interest in contributing to **G1 Concordance** (G1163RT Security Labs).

## Development Setup

```bash
python -m venv .venv
# Windows:
.venv\Scripts\pip install -e ".[dev]"
# Linux / macOS:
.venv/bin/pip install -e ".[dev]"

# Install pre-commit hooks (includes gitleaks secret scanning)
pre-commit install
```

## Non-Negotiable Architectural Invariants

1. **Read-Only, Enforced — Not Assumed**: Extractors test account privileges strictly via catalog views (`pg_roles`, `has_table_privilege`, `information_schema`). Trial writes—rolled back or otherwise—are forbidden.
2. **Free-Text-Only Sanitization**: Sanitization redacts PII/credential patterns from free-text fields (`comment`, `description`, `view_sql`, `enum_values`) and **never** mutates structural identifiers (`schema`, `table`, `column` names).
3. **Cohesion-Enforced Clustering**: Naive connected-components clustering is forbidden. Every cluster must enforce intra-cluster pairwise cohesion and respect `must-link` / `cannot-link` decision constraints.
4. **False-Merge Asymmetry**: A false merge is worse than a missed match. Changes to matching thresholds or scoring must report precision and recall separately via the ground-truth harness.
5. **Deterministic No-AI Mode**: Running without an AI provider must succeed end-to-end and produce byte-for-byte identical canonical outputs for the same estate and configuration.
6. **Secret Hygiene**: Zero API keys, tokens, passwords, or real credentials in source, tests, fixtures, examples, screenshots, or docs. Every PR must pass `gitleaks`.
7. **Pure-Python PDF Generation**: Both the PyPI package and Docker image use pure-Python ReportLab for PDF generation. Native HTML-to-PDF stacks (WeasyPrint/GTK, bundled Chromium) are prohibited.
8. **Standalone Design**: G1 Concordance has zero runtime dependencies on any other G1 product.

## Pull Request Checklist

- [ ] Unit tests added/updated (`pytest tests/unit -v`)
- [ ] Postgres dialect changes verified against a live containerized Postgres fixture (`pytest tests/integration -v`)
- [ ] Ground-truth precision/recall and No-AI determinism harness passing (`pytest tests/ground_truth -v`)
- [ ] `ruff check src tests` clean
- [ ] `gitleaks` clean with zero findings
- [ ] Output schema changes versioned in `schemas/` and logged in `schemas/CHANGELOG.md`

---
G1163RT Security Labs · ops@g1163rt.ai
