from unittest.mock import MagicMock

import pytest

from orin.config import Config
from orin.intake import DocumentIntake
from orin.ml_model import SmallLMModel


def test_unreadable_pdf_is_rejected_before_classification(tmp_path, monkeypatch):
    import pdfplumber

    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.7\nno-xref")
    monkeypatch.setattr(pdfplumber, "open", MagicMock(side_effect=ValueError("Bad PDF")), raising=False)
    intake = DocumentIntake(
        date_extractor=MagicMock(),
        status_classifier=MagicMock(),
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
    intake = DocumentIntake(vendor_master_list=[master], date_extractor=MagicMock())

    record = intake.analyze(str(path))

    assert (record.error, record.doc_type, record.vendor) == (None, "PO", expected)


def test_opening_purchase_order_beats_filename_and_model_without_guessing_vendor(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "_instance", Config(SMALL_LM_ENABLED=True, RFDETR_MODEL_PATH=""))
    guess = MagicMock(return_value={"doc_type": "SOW", "vendor": "Quillon Freight Corp."})
    monkeypatch.setattr(SmallLMModel, "is_available", lambda _self: True)
    monkeypatch.setattr(SmallLMModel, "analyze", guess)
    path = tmp_path / "order.txt"
    path.write_text("Purchase Order\nCustomer: Pine Ridge Inc.\nParties will agree on the supplier later.")
    intake = DocumentIntake(vendor_master_list=["Larkspur Systems LLC"], date_extractor=MagicMock())

    record = intake.analyze(str(path), original_name="Larkspur NDA.txt")

    assert (record.error, record.doc_type, record.vendor) == (None, "PO", "")
    assert record.type_evidence.trace() == {
        "state": "supported", "source_heading": "Purchase Order", "source_span": "Purchase Order",
    }
    guess.assert_not_called()


@pytest.mark.parametrize(("source", "state"), [
    ("The archive will send a copy to the reviewer next week.", "insufficient"),
    ("", "unreadable"),
    ("\n \t\x00\n", "unreadable"),
])
def test_filename_labels_do_not_establish_type(tmp_path, source, state):
    small_lm = MagicMock()
    small_lm.is_available.return_value = False
    path = tmp_path / "MSA.txt"
    path.write_text(source)

    record = DocumentIntake(date_extractor=MagicMock(), small_lm=small_lm).analyze(str(path))

    assert (record.error, record.doc_type, record.vendor) == (None, "MSA", "")
    assert record.type_evidence.trace() == {"state": state, "source_heading": None, "source_span": None}


@pytest.mark.parametrize(("source", "label", "state", "heading", "span"), [
    ("Invoice\nInvoice number: FC-101\nAmount due: $70.00\nReference to a prior purchase order.",
     "CONTRACT", "unsupported", "Invoice", "Invoice\nInvoice number: FC-101\nAmount due: $70.00"),
    ("Tax  Invoice\nAmount due: USD 1,200.00\nInvoice number: TT-812\n\nPaid by bank transfer.",
     "CONTRACT", "unsupported", "Tax  Invoice", "Tax  Invoice\nAmount due: USD 1,200.00\nInvoice number: TT-812"),
    ("Invoice\nInvoice number: FC-101", "NDA", "insufficient", None, None),
    ("Invoice\nInvoice number: FC-101\nAmount due: pending", "NDA", "insufficient", None, None),
    ("Invoice\nInvoice number: FC-101\nThe following sample shows the format.\nAmount due: $70.00",
     "NDA", "insufficient", None, None),
    ("Sample invoice\nInvoice\nInvoice number: FC-101\nAmount due: $70.00",
     "NDA", "insufficient", None, None),
    ("Tax Invoice\nInvoice number: FC-101\fAmount due: $70.00", "NDA", "insufficient", None, None),
    ("Purchase Order\nPayment requires an invoice number and amount due from the supplier.",
     "PO", "supported", "Purchase Order", "Purchase Order"),
    ("Confidential\nRook Hollow | Contract ID: RH-21\nMaster Services Agreement\nThe parties agree to these terms.",
     "MSA", "supported", "Master Services Agreement", "Master Services Agreement"),
    ("Purchase Order\nStatement of Work\nBuyer: Willow Reach LLC", "NDA", "insufficient", None, None),
])
def test_source_evidence_requires_an_unambiguous_opening(tmp_path, monkeypatch, source, label, state, heading, span):
    monkeypatch.setattr(Config, "_instance", Config(SMALL_LM_ENABLED=True, RFDETR_MODEL_PATH=""))
    path = tmp_path / "NDA.txt"
    path.write_text(source)

    small_lm = MagicMock()
    small_lm.analyze.return_value = {"doc_type": "NDA", "vendor": "Unverified Inc."}
    record = DocumentIntake(date_extractor=MagicMock(), small_lm=small_lm).analyze(str(path))

    assert (record.error, record.doc_type) == (None, label)
    assert record.type_evidence.trace() == {"state": state, "source_heading": heading, "source_span": span}
    assert not record.vendor
    assert record.requires_review
    if state == "insufficient":
        small_lm.analyze.assert_called_once_with(source)
        assert record.vendor_evidence["model_vendor"] == "ignored"
    else:
        small_lm.analyze.assert_not_called()
