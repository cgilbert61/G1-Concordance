"""Verify the built g1_concordance wheel in a clean isolated venv outside the repo tree."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = REPO_ROOT / "dist"


def main() -> None:
    wheels = sorted(DIST_DIR.glob("g1_concordance-*.whl"))
    if not wheels:
        raise FileNotFoundError(f"No wheel found in {DIST_DIR}. Run `python -m build` first.")
    wheel = wheels[-1]
    print(f"Verifying wheel: {wheel.name}")

    with tempfile.TemporaryDirectory(prefix="g1c_wheel_verify_") as tmp:
        tmp_path = Path(tmp)
        venv_dir = tmp_path / "venv"
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)

        bin_dir = venv_dir / ("Scripts" if sys.platform == "win32" else "bin")
        py = bin_dir / ("python.exe" if sys.platform == "win32" else "python")
        cli = bin_dir / ("g1-concordance.exe" if sys.platform == "win32" else "g1-concordance")

        subprocess.run([str(py), "-m", "pip", "install", "--quiet", str(wheel)], check=True)

        # 1. Verify CLI --check-mode outside repo tree
        chk = subprocess.run([str(cli), "--check-mode"], cwd=str(tmp_path), check=True, capture_output=True, text=True)
        print("CLI --check-mode:", chk.stdout.strip())

        # 2. Run sample estate scan, PDF generation, and Ed25519 signature verification
        data_dir = tmp_path / "data"
        out_dir = tmp_path / "out"
        subprocess.run(
            [str(cli), "init", "--project", "wheel_test", "--data-dir", str(data_dir), "--sample-estate"],
            cwd=str(tmp_path),
            check=True,
        )
        subprocess.run(
            [str(cli), "scan", "--project", "wheel_test", "--data-dir", str(data_dir), "--output-dir", str(out_dir), "--no-ai"],
            cwd=str(tmp_path),
            check=True,
        )
        subprocess.run(
            [str(cli), "verify-statement", str(out_dir / "coverage_statement.json")],
            cwd=str(tmp_path),
            check=True,
        )
        assert (out_dir / "dossier.pdf").read_bytes().startswith(b"%PDF-")
        assert (out_dir / "coverage_statement.pdf").read_bytes().startswith(b"%PDF-")
        print("Isolated wheel verification PASSED.")


if __name__ == "__main__":
    main()
