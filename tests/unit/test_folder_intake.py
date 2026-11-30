import json
import os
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


@pytest.mark.parametrize("first, then", [(False, True), (True, False)])
def test_switching_layout_does_not_refile_filed_documents(tmp_path, first, then):
    vendor = tmp_path / "Meridian"
    vendor.mkdir()
    (vendor / "sow.txt").write_text("Statement of Work\nFictional pump inspection.")
    first_run = DocumentProcessor(str(tmp_path))
    first_run.process_contracts_enhanced(create_subfolders=first)
    published = {p: p.read_bytes() for p in vendor.rglob("*.txt")}
    registry = tmp_path / first_run.cfg.REGISTRY_FILE_NAME
    before = registry.read_bytes()

    rerun = DocumentProcessor(str(tmp_path))
    rerun.process_contracts_enhanced(create_subfolders=then)

    assert rerun.results["successful"] == []
    assert {p: p.read_bytes() for p in vendor.rglob("*.txt")} == published
    assert registry.read_bytes() == before


def test_changed_output_is_imported_even_when_its_mtime_is_preserved(tmp_path):
    vendor = tmp_path / "Meridian"
    vendor.mkdir()
    (vendor / "sow.txt").write_text("Statement of Work\nFictional pump inspection.")
    first = DocumentProcessor(str(tmp_path))
    first.process_contracts_enhanced(create_subfolders=False)
    output = Path(first.results["successful"][0]["new_path"])
    stat = output.stat()
    output.write_text("Non-Disclosure Agreement\nFictional supplier obligations.")
    os.utime(output, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    rerun = DocumentProcessor(str(tmp_path))
    rerun.process_contracts_enhanced(create_subfolders=False)

    assert [Path(row["original"]) for row in rerun.results["successful"]] == [output]


@pytest.mark.parametrize("subfolders", [True, False])
def test_directory_at_sidecar_path_does_not_reject_source(tmp_path, subfolders):
    vendor = tmp_path / "Meridian"
    (vendor / "source.metadata.json").mkdir(parents=True)
    source = vendor / "source.txt"
    source.write_text("Statement of Work\nFictional pump inspection.")
    processor = DocumentProcessor(str(tmp_path))

    processor.process_contracts_enhanced(create_subfolders=subfolders)

    assert processor.results["errors"] == []
    assert [Path(row["original"]) for row in processor.results["successful"]] == [source]


@pytest.mark.parametrize("move_folder", [False, True])
def test_upgrade_does_not_refile_unchanged_legacy_flat_output(tmp_path, move_folder):
    vendor = tmp_path / "Meridian"
    vendor.mkdir()
    (vendor / "sow.txt").write_text("Statement of Work\nFictional pump inspection.")
    first = DocumentProcessor(str(tmp_path))
    first.process_contracts_enhanced(create_subfolders=False)
    output = Path(first.results["successful"][0]["new_path"])
    sidecar = output.with_suffix(".metadata.json")
    legacy = json.loads(sidecar.read_text())
    legacy.pop("content_sha256")
    sidecar.write_text(json.dumps(legacy))
    registry = tmp_path / first.cfg.REGISTRY_FILE_NAME
    saved_registry = registry.read_bytes()
    if move_folder:
        vendor.rename(tmp_path / "Renamed")

    restarted = DocumentProcessor(str(tmp_path))
    restarted.process_contracts_enhanced(create_subfolders=False)

    assert restarted.results["successful"] == []
    assert registry.read_bytes() == saved_registry
