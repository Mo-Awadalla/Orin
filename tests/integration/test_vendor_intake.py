from unittest.mock import MagicMock

import pytest

from orin.config import Config
from orin.extractors import TextExtractor
from orin.intake import DocumentIntake


def _write_pdf(path, items):
    """One letter page with Helvetica text placed at (x, y) points from the bottom left.

    An item may add "btt" to run its text bottom to top, as on a page turned a quarter.
    """
    content = b"".join(
        b"BT /F0 10 Tf %s (%s) Tj ET\n" % (
            b"0 1 -1 0 %d %d Tm" % (x, y) if rest == ["btt"] else b"%d %d Td" % (x, y),
            text.encode("ascii"),
        )
        for x, y, text, *rest in items
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F0 5 0 R >> >> "
        b"/Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n%s\nendobj\n" % (number, obj))
    start = len(data)
    data.extend(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    data.extend(b"".join(b"%010d 00000 n \n" % offset for offset in offsets))
    data.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start))
    path.write_bytes(data)


@pytest.fixture
def intake(monkeypatch):
    monkeypatch.setattr(Config, "_instance", Config(SMALL_LM_ENABLED=True))
    lm = MagicMock()
    lm.is_available.return_value = True
    status = MagicMock()
    status.analyze_signatures.return_value = ("supporting", {})
    return DocumentIntake(
        text_extractor=TextExtractor(ocr_backend=MagicMock()),
        date_extractor=MagicMock(),
        status_classifier=status,
        small_lm=lm,
    )


def test_role_columns_name_the_vendor_even_when_the_model_names_the_customer(tmp_path, intake):
    path = tmp_path / "upload.pdf"
    _write_pdf(path, [
        (60, 720, "KESTREL TECHNOLOGIES INC."),
        (60, 700, "SCOPE OF WORK FOR DATA LAKE PILOT"),
        (60, 670, "Customer"), (330, 670, "Supplier"),
        (60, 655, "Riverton Manufacturing"), (330, 655, "Kestrel Technologies Inc."),
        (60, 625, "The supplier will deliver the pilot in four phases with written sign-off."),
    ])
    intake.small_lm.analyze.return_value = {"doc_type": "", "vendor": "Riverton Manufacturing"}

    record = intake.analyze(str(path))

    assert (record.error, record.vendor) == (None, "Kestrel Technologies Inc.")
    assert record.vendor_evidence["state"] == "grounded"


def test_contractor_definition_survives_an_unlisted_title_and_an_unparsed_model_answer(tmp_path, intake):
    path = tmp_path / "bbd4.txt"
    path.write_text(
        "Ilford Labs Ltd.\nFramework Services Agreement\nReference DOC-9929-N\n"
        'Between Ilford Labs Ltd. (the "Contractor") and Riverton Manufacturing (the "Company").\n'
        "This agreement sets out the terms on which Ilford Labs Ltd. will provide services to "
        "Riverton Manufacturing from time to time."
    )
    intake.small_lm.analyze.return_value = {"doc_type": "", "vendor": ""}

    record = intake.analyze(str(path))

    assert record.vendor == "Ilford Labs Ltd."


@pytest.mark.parametrize("model_vendor", ["Fenwick Analytics LLP", "Fenwick Analytics LLP Riverton Manufacturing"])
def test_mutual_parties_get_no_vendor_from_the_model(tmp_path, intake, model_vendor):
    path = tmp_path / "15efc729c7b7f135.txt"
    path.write_text(
        "Fenwick Analytics LLP\nEvaluation and Confidentiality Undertaking\n"
        'Between Fenwick Analytics LLP (the "Party A") and Riverton Manufacturing (the "Party B").\n'
        "To protect material shared during their discussions, the parties agree as follows."
    )
    intake.small_lm.analyze.return_value = {"doc_type": "NDA", "vendor": model_vendor}

    record = intake.analyze(str(path))

    assert (record.vendor, record.doc_type) == ("", "NDA")
    assert record.vendor_evidence["state"] == "none"


def test_competing_suppliers_are_not_resolved_by_the_model(tmp_path, intake):
    path = tmp_path / "order.txt"
    path.write_text("Purchase Order\nSupplier: Alder Quay LLC\nCustomer: Pine Ridge Inc.\n"
                    "Delivery is due Friday.\nFor the Supplier:\nBirch Vale LLC")
    intake.small_lm.analyze.return_value = {"doc_type": "PO", "vendor": "Alder Quay LLC"}

    record = intake.analyze(str(path))

    assert record.vendor == ""
    assert record.vendor_evidence["state"] == "incompatible"


@pytest.mark.parametrize("name", [
    None, "Quillon_PO_2026.txt", "7f19d2.txt", "Pine Ridge_PO_2026.txt", "Quillon Freight Corp.txt",
])
def test_the_upload_name_cannot_change_the_vendor(tmp_path, intake, name):
    path = tmp_path / "scratch-7f3a.txt"
    path.write_text("Customer: Pine Ridge Inc.\nThe parties will agree the delivery schedule separately.")
    intake.small_lm.analyze.return_value = {"doc_type": "PO", "vendor": "Quillon Freight Corp."}

    record = intake.analyze(str(path), original_name=name)

    assert (record.vendor, record.vendor_evidence["state"]) == ("", "none")


def test_stacked_role_labels_head_columns_of_unregistered_names(tmp_path, intake):
    path = tmp_path / "order.pdf"
    _write_pdf(path, [
        (60, 720, "SEASIDE CHOIR"), (60, 700, "PURCHASE ORDER"),
        (60, 670, "BUYER / CLIENT"), (330, 670, "SUPPLIER / VENDOR"),
        (60, 655, "Halvine Rook Archive"), (330, 655, "Tessaly Brine Materials"),
        (60, 625, "DESCRIPTION"), (450, 625, "QUANTITY"),
    ])
    intake.small_lm.analyze.return_value = {"doc_type": "", "vendor": ""}

    assert intake.analyze(str(path)).vendor == "Tessaly Brine Materials"


@pytest.mark.parametrize(("items", "vendor"), [
    ([(330, 645, "SUPPLYING PARTY"), (330, 632, "Corlan Vesk Instruments"),
      (60, 560, "Delivery follows written acceptance.")], "Corlan Vesk Instruments"),
    ([(330, 645, "SUPPLYING PARTY"), (60, 632, "Corlan Vesk Instruments")], ""),
    ([(60, 645, "SUPPLIER"), (60, 632, "General Obligations"),
      (60, 619, "The supplier delivers the goods on time.")], ""),
], ids=["block-beneath", "other-column", "heading-and-section"])
def test_a_label_without_a_colon_names_only_an_entity_set_beneath_it(tmp_path, intake, items, vendor):
    path = tmp_path / "order.pdf"
    _write_pdf(path, [(60, 700, "EQUIPMENT ORDER"), (60, 670, "Customer: Pine Ridge Museum"), *items])
    intake.small_lm.analyze.return_value = {"doc_type": "", "vendor": ""}

    assert intake.analyze(str(path)).vendor == vendor


@pytest.mark.parametrize(("label", "vendor"), [
    ("Quoted service provider", "Qorvane Mill Services"),
    ("Contracted carrier", "Qorvane Mill Services"),
    ("Former supplier", ""),
    ("Proposed supplier", ""),
])
def test_a_role_qualifier_keeps_the_party_in_scope_unless_it_places_it_outside(tmp_path, intake, label, vendor):
    path = tmp_path / "quote.txt"
    path.write_text(f"Service Quote\nOrdered by: Elmira Cove Library\n{label}: Qorvane Mill Services\n")
    intake.small_lm.analyze.return_value = {"doc_type": "", "vendor": ""}

    assert intake.analyze(str(path)).vendor == vendor


def test_a_label_set_along_the_page_edge_is_read_in_its_own_direction(tmp_path, intake):
    path = tmp_path / "booking.pdf"
    _write_pdf(path, [
        (60, 700, "FREIGHT BOOKING"),
        (60, 670, "Requesting client: Marlow Fen Gallery"),
        (545, 355, "CONTRACTED CARRIER: Hesketh Parvane Carriers", "btt"),
        (60, 600, "DESCRIPTION"), (450, 600, "QUANTITY"),
    ])
    intake.small_lm.analyze.return_value = {"doc_type": "", "vendor": ""}

    record = intake.analyze(str(path))

    assert "CONTRACTED CARRIER: Hesketh Parvane Carriers" in record.text_content
    assert record.vendor == "Hesketh Parvane Carriers"
