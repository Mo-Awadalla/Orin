from unittest.mock import MagicMock

import pytest

from orin.config import Config
from orin.intake import DocumentIntake


def test_unreadable_pdf_is_rejected_before_classification(tmp_path, monkeypatch):
    import pdfplumber

    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.7\nno-xref")
    monkeypatch.setattr(pdfplumber, "open", MagicMock(side_effect=ValueError("Bad PDF")), raising=False)
    intake = DocumentIntake(
        date_extractor=MagicMock(),
        doc_type_classifier=MagicMock(),
        status_classifier=MagicMock(),
        small_lm=MagicMock(),
        smart_reader=MagicMock(),
    )

    record = intake.analyze(str(corrupt))

    assert record.error == "PDF could not be parsed"
    intake.smart_reader.read.assert_not_called()


@pytest.mark.parametrize(
    ("master", "expected"),
    [("Larkspur Systems LLC", "Larkspur System LLC"), ("LARKSPUR  SYSTEM LLC", "LARKSPUR  SYSTEM LLC")],
)
def test_explicit_identity_only_canonicalizes_exact_master_entry(tmp_path, master, expected):
    path = tmp_path / "draft.txt"
    path.write_text("Purchase Order\nVendor: Larkspur System LLC\nBuyer: Pine Ridge Inc.")
    lm = MagicMock()
    intake = DocumentIntake(small_lm=lm, vendor_master_list=[master], date_extractor=MagicMock())

    record = intake.analyze(str(path))

    assert (record.error, record.doc_type, record.vendor) == (None, "PO", expected)
    lm.analyze.assert_not_called()
    lm.is_available.assert_not_called()


@pytest.mark.parametrize("lm_available", [True, False])
def test_without_source_roles_no_vendor_is_named_and_the_model_vendor_is_ignored(
    tmp_path, monkeypatch, lm_available
):
    monkeypatch.setattr(Config, "_instance", Config(SMALL_LM_ENABLED=True))
    path = tmp_path / "order.txt"
    text = "Purchase Order\nCustomer: Pine Ridge Inc.\nParties will agree on the supplier later."
    path.write_text(text)
    lm = MagicMock()
    lm.is_available.return_value = lm_available
    lm.analyze.return_value = {"doc_type": "SOW", "vendor": "Quillon Freight Corp."}
    intake = DocumentIntake(
        small_lm=lm, vendor_master_list=["Larkspur Systems LLC"], date_extractor=MagicMock()
    )

    record = intake.analyze(str(path), original_name="Larkspur System LLC.txt")

    assert (record.error, record.doc_type, record.vendor) == (None, "SOW" if lm_available else "PO", "")
    if lm_available:
        lm.analyze.assert_called_once_with(text)
    else:
        lm.analyze.assert_not_called()


def test_empty_text_uses_fallback_without_loading_small_lm(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "_instance", Config(SMALL_LM_ENABLED=True))
    path = tmp_path / "MSA.txt"
    path.touch()
    lm = MagicMock()
    lm.is_available.side_effect = AssertionError("empty text should not load the model")
    intake = DocumentIntake(small_lm=lm, date_extractor=MagicMock())

    record = intake.analyze(str(path))

    assert (record.error, record.doc_type, record.vendor) == (None, "MSA", "")
