## Summary
Describe the changes and motivation.

## Checklist
- [ ] Tests added/updated and passing (`pytest tests/unit -v`)
- [ ] `ruff check src tests` clean
- [ ] `gitleaks` clean (zero credentials or tokens anywhere)
- [ ] Read-only catalog-only invariant preserved (no trial writes)
- [ ] Free-text-only sanitization invariant preserved (no structural identifier mutation)
- [ ] Cohesion-enforced clustering invariant preserved (no naive connected components)
- [ ] Output schema changes versioned in `schemas/` and documented in `schemas/CHANGELOG.md`
