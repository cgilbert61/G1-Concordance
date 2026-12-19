"""Reproducible end-to-end demo using the bundled sample estate (No-AI deterministic mode)."""

from __future__ import annotations

import tempfile
from pathlib import Path

from g1_concordance import Concordance, materialize_sample_estate, verify_coverage_statement


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="g1c_demo_") as tmp:
        root = Path(tmp)
        client = Concordance(root / "data")
        proj = client.open_project("sample_estate")
        try:
            cfg = materialize_sample_estate(root / "catalogs")
            proj.save_config(cfg, actor="Demo Operator")
            res = proj.run_scan(no_ai=True)
            ver = verify_coverage_statement(
                res.artifacts["coverage_statement_json"],
                trusted_fingerprint=proj.keypair.fingerprint,
            )
            print(f"Run ID:               {res.run_id}")
            print(f"Concepts Found:       {len(res.concepts)}")
            print(f"Conflicts Queued:     {len(res.conflicts)}")
            print(f"Orphan Tables:        {len(res.orphan_datasets)}")
            print(f"Coverage Valid:       {ver.valid} (fp={ver.fingerprint[:16]}...)")
            print("Artifacts generated:")
            for name, path in res.artifacts.items():
                print(f"  - {name}: {path.name} ({path.stat().st_size} bytes)")
        finally:
            proj.close()


if __name__ == "__main__":
    main()
