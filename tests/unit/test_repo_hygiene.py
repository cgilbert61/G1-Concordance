"""Repository hygiene tests enforcing §4 and §7 invariants."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = ["src", "schemas", "docs", "examples", "benchmarks", "scripts"]
SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
]


def test_no_secrets_or_proprietary_combine_refs_in_public_repo() -> None:
    checked = 0
    for rel in SCAN_DIRS:
        base = REPO_ROOT / rel
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix in {".pyc", ".pdf", ".png", ".duckdb"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            checked += 1
            for pat in SECRET_PATTERNS:
                assert not pat.search(text), f"Secret-like pattern found in {path}"
            assert "G1 COMBINE" not in text, f"Unexpected COMBINE reference in {path}"
    assert checked > 10
