import subprocess
import sys

import pytest


def test_scanned_and_mixed_pdfs_are_byte_reproducible(tmp_path):
    script = """
import importlib.util
import sys
from pathlib import Path

if any(importlib.util.find_spec(name) is None for name in ('reportlab', 'pypdfium2')):
    sys.exit(77)
from benchmarks.filing_evidence.controlled import build_pdf

row = {'vendor': 'Northwind Components', 'client': 'Meridian Labs', 'kind': 'supply',
       'source_text': 'Northwind Components shall deliver components to Meridian Labs.'}
root = Path(sys.argv[1])
for quality in ('clean_scan', 'mixed'):
    for suffix in ('first', 'second'):
        build_pdf(row, 2, quality, 'none', root / f'{quality}-{suffix}.pdf')
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=False)
    if result.returncode == 77:
        pytest.skip("PDF generator dependencies are optional")
    result.check_returncode()
    for quality in ("clean_scan", "mixed"):
        first = tmp_path / f"{quality}-first.pdf"
        second = tmp_path / f"{quality}-second.pdf"
        assert first.read_bytes() == second.read_bytes()
