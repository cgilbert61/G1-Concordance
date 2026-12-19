# Python SDK & Plugin Guide

G1 Concordance is a Python library first (`g1_concordance`). The CLI and local Setup Console wrap the same engine.

## Quick SDK Example

```python
from pathlib import Path
from g1_concordance import Concordance, materialize_sample_estate, verify_coverage_statement

client = Concordance(Path(".concordance"))
project = client.open_project("my_estate")
try:
    config = materialize_sample_estate(Path(".concordance/sample"))
    project.save_config(config, actor="Alex Rivera")
    result = project.run_scan(no_ai=True)

    verification = verify_coverage_statement(
        result.artifacts["coverage_statement_json"],
        trusted_fingerprint=project.keypair.fingerprint,
    )
    assert verification.valid
    print(f"Concepts: {len(result.concepts)}, Conflicts: {len(result.conflicts)}")
finally:
    project.close()
```

## Plugin Interfaces (`g1_concordance.plugins` & `g1_concordance.ai`)

1. **Database Dialect Packs**: Subclass `DialectPack`, set `dialect_name`, implement `test_connection_and_read_only` (catalog views only, zero trial writes) and `extract_chunks`, and decorate with `@register_dialect`.
2. **SaaS Describe Connectors (Phase 3)**: Subclass `SaaSConnector` and implement `describe_objects`.
3. **AI Provider Adapters**: Subclass `AIProviderAdapter` covering the 5 narrow jobs (`expand_abbreviations`, `compute_embeddings`, `analyze_stored_procedure`, `draft_definition`, `draft_conflict_question`).
4. **Graph Storage Backends**: Subclass `GraphStore` (`g1_concordance.storage.GraphStore`).

---
G1163RT Security Labs · ops@g1163rt.ai
