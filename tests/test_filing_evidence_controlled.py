import pytest


def test_scanned_and_mixed_pdfs_are_byte_reproducible(tmp_path):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdfium2")
    from benchmarks.filing_evidence.controlled import build_pdf

    row = {
        "vendor": "Northwind Components", "client": "Meridian Labs", "kind": "supply",
        "source_text": "Northwind Components shall deliver components to Meridian Labs.\n"
                       "Payment is due within thirty days.",
    }
    for quality in ("clean_scan", "mixed"):
        first, second = tmp_path / "first.pdf", tmp_path / "second.pdf"
        build_pdf(row, 2, quality, "none", first)
        build_pdf(row, 2, quality, "none", second)
        assert first.read_bytes() == second.read_bytes()
