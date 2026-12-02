import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from shutil import copy2

import pytest

from orin.config import Config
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


def test_a_folder_name_does_not_become_the_vendor(tmp_path):
    for folder in ("Clearshore Freight", "Harbor Mills Contracts"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "order.txt").write_text("Purchase Order\nCustomer: Pine Ridge Inc.\nShip on Friday.")
    processor = DocumentProcessor(str(tmp_path))
    processor.process_contracts_enhanced(create_subfolders=False)
    sidecars = [json.loads(path.read_text()) for path in tmp_path.glob("*/*.metadata.json")]
    assert len(sidecars) == 2
    assert all(row["vendor"] == "" and row["review_required"] and row["vendor_evidence"]["state"] == "none"
               for row in sidecars)


def test_a_provisional_type_requires_review_in_the_folder_sidecar(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "_instance", replace(Config.get(), SMALL_LM_ENABLED=False))
    folder = tmp_path / "Juniper"
    folder.mkdir()
    source = folder / "Juniper_MSA.txt"
    source.write_text("Supplier: Juniper Reach LLC\nCustomer: Mallow Bay Inc.\nDelivery dates are listed separately.")

    processor = DocumentProcessor(str(tmp_path))
    processor.process_contracts_enhanced(create_subfolders=False)

    sidecar, = folder.glob("*.metadata.json")
    metadata = json.loads(sidecar.read_text())
    assert metadata["vendor_evidence"]["state"] == "grounded"
    assert metadata["signature_analysis"]["review_required"] is False
    assert metadata["document_type"] == "MSA"
    assert metadata["type_evidence"]["state"] == "insufficient"
    assert metadata["review_required"] is True
    assert metadata["retention_category"] == "review_required"


def _run_folder_process(script, *args):
    subprocess.run(
        [sys.executable, "-c", script, *map(str, args)],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "SMALL_LM_ENABLED": "0"},
        check=True,
    )


def _run_intake(folder, *, subfolders=False):
    _run_folder_process(
        "import sys; from orin.processor import DocumentProcessor; "
        "DocumentProcessor(sys.argv[1]).process_contracts_enhanced(create_subfolders=sys.argv[2] == '1')",
        folder,
        int(subfolders),
    )


def _write_statement_of_work(path, body):
    paragraphs = ("Statement of Work", "Supplier: Meridian Ltd.", body)
    if path.suffix == ".docx":
        _run_folder_process(
            "import sys; from docx import Document\n"
            "doc = Document()\n"
            "for paragraph in sys.argv[2:]: doc.add_paragraph(paragraph)\n"
            "doc.save(sys.argv[1])",
            path,
            *paragraphs,
        )
    else:
        path.write_bytes("\n".join(paragraphs).encode("utf-8"))
    return path.read_bytes()


def _folder_bytes(folder):
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}


@pytest.mark.parametrize(
    ("first_extension", "second_extension", "subfolders"),
    [("txt", "docx", False), ("docx", "txt", False), ("txt", "docx", True)],
    ids=["text-first-flat", "word-first-flat", "text-first-organized"],
)
def test_restarts_keep_cross_extension_documents_and_sidecars_separate(
    tmp_path, first_extension, second_extension, subfolders
):
    vendor = tmp_path / "Meridian"
    vendor.mkdir()
    first_source = vendor / f"a.{first_extension}"
    first_bytes = _write_statement_of_work(first_source, "Inspect the first site.")
    output = vendor / "Meridian_supporting" if subfolders else vendor
    registry = tmp_path / "_backend_tracking_registry.json"
    stem = "AGMT_MeridianLtd_statementOfWork_001"
    first_name = f"{stem}.{first_extension}"
    first_sidecar = f"{stem}.metadata.json"

    _run_intake(tmp_path, subfolders=subfolders)
    first = _folder_bytes(output)
    assert not first_source.exists()
    assert set(first) == {first_name, first_sidecar}
    assert first[first_name] == first_bytes
    assert json.loads(first[first_sidecar])["new_filename"] == first_name
    assert json.loads(registry.read_bytes())["total_documents"] == 1

    second_source = vendor / f"b.{second_extension}"
    second_bytes = _write_statement_of_work(second_source, "Inspect the second site.")
    orphan_sidecar = f"{stem}_conflict01.metadata.json"
    orphan_bytes = b'{"new_filename": "unrelated.docx"}\n'
    (output / orphan_sidecar).write_bytes(orphan_bytes)
    second_name = f"{stem}_conflict02.{second_extension}"
    second_sidecar = f"{stem}_conflict02.metadata.json"

    _run_intake(tmp_path, subfolders=subfolders)
    second = _folder_bytes(output)
    registry_before_restart = registry.read_bytes()
    _run_intake(tmp_path, subfolders=subfolders)

    assert not second_source.exists()
    assert set(second) == {
        first_name, first_sidecar, orphan_sidecar, second_name, second_sidecar,
    }
    assert second[first_name] == first_bytes
    assert second[first_sidecar] == first[first_sidecar]
    assert second[orphan_sidecar] == orphan_bytes
    assert second[second_name] == second_bytes
    assert json.loads(second[second_sidecar])["new_filename"] == second_name
    assert json.loads(registry_before_restart)["total_documents"] == 2
    assert _folder_bytes(output) == second
    assert registry.read_bytes() == registry_before_restart


def test_flat_replacement_with_preserved_mtime_is_not_hidden_by_stale_sidecar(tmp_path):
    vendor = tmp_path / "Meridian"
    vendor.mkdir()
    original = b"Statement of Work\nSupplier: Meridian Ltd.\nInspect site alpha."
    replacement = b"Statement of Work\nSupplier: Meridian Ltd.\nInspect site bravo."
    (vendor / "a.txt").write_bytes(original)
    stem = "AGMT_MeridianLtd_statementOfWork_001"
    filed = vendor / f"{stem}.txt"
    stale_sidecar = vendor / f"{stem}.metadata.json"
    registry = tmp_path / "_backend_tracking_registry.json"

    _run_intake(tmp_path)
    assert filed.read_bytes() == original
    stale_bytes = stale_sidecar.read_bytes()
    assert json.loads(registry.read_bytes())["total_documents"] == 1
    stat = filed.stat()
    new_source = tmp_path / "replacement.txt"
    new_source.write_bytes(replacement)
    os.utime(new_source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    new_source.replace(filed)

    _run_intake(tmp_path)
    second = _folder_bytes(vendor)
    registry_before_restart = registry.read_bytes()
    _run_intake(tmp_path)

    new_name = f"{stem}_conflict01.txt"
    new_sidecar = f"{stem}_conflict01.metadata.json"
    assert set(second) == {stale_sidecar.name, new_name, new_sidecar}
    assert second[stale_sidecar.name] == stale_bytes
    assert second[new_name] == replacement
    assert json.loads(second[new_sidecar])["new_filename"] == new_name
    assert json.loads(registry_before_restart)["total_documents"] == 2
    assert _folder_bytes(vendor) == second
    assert registry.read_bytes() == registry_before_restart


def test_flat_intake_does_not_trust_sidecars_under_incoming(tmp_path):
    vendor = tmp_path / "North"
    vendor.mkdir()
    original = b"Purchase Order\nVendor: Alder Quay LLC"
    replacement = b"Purchase Order\nVendor: Birch Vale LLC"
    (vendor / "alpha.txt").write_bytes(original)
    original_name = "K_AlderQuayLLC_purchaseOrder_001.txt"
    replacement_name = "K_BirchValeLLC_purchaseOrder_001.txt"
    original_sidecar_name = "K_AlderQuayLLC_purchaseOrder_001.metadata.json"
    replacement_sidecar_name = "K_BirchValeLLC_purchaseOrder_001.metadata.json"
    registry = tmp_path / "_backend_tracking_registry.json"

    _run_intake(tmp_path)
    assert json.loads(registry.read_bytes())["total_documents"] == 1
    old_sidecar = (vendor / original_sidecar_name).read_bytes()
    relocated = vendor.rename(tmp_path / "relocated")
    vendor.mkdir()
    incoming = relocated.rename(vendor / "incoming")
    restored = incoming / "restored"
    restored.mkdir()
    new_source = Path(copy2(incoming / original_name, restored))
    copied_sidecar = Path(copy2(incoming / original_sidecar_name, restored))
    mtime = new_source.stat().st_mtime_ns
    new_source.write_bytes(replacement)
    os.utime(new_source, ns=(mtime, mtime))

    _run_intake(tmp_path)
    published = _folder_bytes(vendor)
    assert set(published) == {
        original_name, original_sidecar_name, replacement_name, replacement_sidecar_name,
    }
    assert published[original_name] == original
    assert published[replacement_name] == replacement
    assert json.loads(published[replacement_sidecar_name])["vendor"] == "Birch Vale LLC"
    assert list(incoming.rglob("*.txt")) == []
    assert (incoming / original_sidecar_name).read_bytes() == old_sidecar
    assert copied_sidecar.read_bytes() == old_sidecar
    registry_before_restart = registry.read_bytes()
    assert json.loads(registry_before_restart)["total_documents"] == 3

    _run_intake(tmp_path)
    assert _folder_bytes(vendor) == published
    assert registry.read_bytes() == registry_before_restart
