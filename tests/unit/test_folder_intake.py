import json
from pathlib import Path

import pytest

from orin.processor import DocumentProcessor


@pytest.mark.parametrize("subfolders", [True, False])
def test_folder_run_files_each_original_once_and_unchanged_rerun_is_idle(tmp_path, subfolders):
    vendor = tmp_path / "Meridian"
    nested = vendor / "incoming" / "Meridian_final"
    nested.mkdir(parents=True)
    first = vendor / "part-a.txt"
    second = nested / "part-b.txt"
    first.write_text("Statement of Work\nField inspection of a fictional intake.")
    second.write_text("Non-Disclosure Agreement\nFictional supplier obligations.")
    expected = {first.read_bytes(), second.read_bytes()}
    processor = DocumentProcessor(str(tmp_path))
    processor.process_contracts_enhanced(create_subfolders=subfolders)
    published = {p: p.read_bytes() for p in vendor.rglob("*.txt")}
    assert set(published.values()) == expected
    assert {Path(row["original"]) for row in processor.results["successful"]} == {first, second}
    assert all(p.with_suffix(".metadata.json").is_file() for p in published)
    registry = tmp_path / processor.cfg.REGISTRY_FILE_NAME
    assert json.loads(registry.read_text())["total_documents"] == 2
    before = registry.read_bytes()
    restarted = DocumentProcessor(str(tmp_path))
    restarted.process_contracts_enhanced(create_subfolders=subfolders)
    assert restarted.results["successful"] == []
    assert {p: p.read_bytes() for p in vendor.rglob("*.txt")} == published
    assert registry.read_bytes() == before
