from contextlib import closing
from dataclasses import replace
from unittest.mock import MagicMock
from zlib import compress

import pdfplumber
import pypdfium2
import pytest
from PIL import Image, ImageDraw

from orin.backends.rfdetr_signature import Detection
from orin.classifiers import DocumentStatusClassifier
from orin.config import Config
from orin.extractors import PageRenderer, TextExtractor
from orin.intake import DocumentIntake

BATES = "BATES LEGAL PRODUCTION COPY CASE A12345 RECORD SERIES 0123456789 CONTROL 9876543210"
NATIVE = "Access to the hosted service is available during the regular business hours stated here."
SCAN = "The scanned page states that all service requests are processed on business days."


def _stream(data, properties=b""):
    return b"<< /Length %d %s >>\nstream\n%s\nendstream" % (len(data), properties, data)


def _write_pdf(path, pages, *, marks=None, page_content=None):
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines, raster in pages:
        page_id = len(objects) + 1
        kids.append(b"%d 0 R" % page_id)
        resources = b"/Font << /F0 3 0 R >>"
        data = b""
        if raster:
            resources += b" /XObject << /Scan %d 0 R >>" % (page_id + 2)
            data = b"q 500 0 0 320 0 0 cm /Scan Do Q\n"
        for i, line in enumerate(lines):
            data += b"BT /F0 10 Tf 15 %d Td (%s) Tj ET\n" % (302 - 20 * i, line.encode("ascii"))
        for field in range((marks or {}).get(len(kids), 0)):
            y = 240 - 35 * field
            data += b"BT /F0 10 Tf 15 %d Td (Signature:) Tj ET\n" % y
            data += b"q 1 w 76 %d m 87 %d 79 %d 95 %d c 106 %d 111 %d 126 %d c S Q\n" % (
                y, y + 12, y - 1, y + 7, y + 15, y - 3, y + 3,
            )
        data += (page_content or {}).get(len(kids), b"")
        objects.extend([
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 500 320] /Resources << %s >> /Contents %d 0 R >>"
            % (resources, page_id + 1),
            _stream(data),
        ])
        if raster:
            color, body = raster
            with Image.new("L", (500, 320), color) as image:
                ImageDraw.Draw(image).text((40, 140), body, fill=0)
                objects.append(_stream(
                    compress(image.tobytes()),
                    b"/Type /XObject /Subtype /Image /Width 500 /Height 320 /ColorSpace /DeviceGray "
                    b"/BitsPerComponent 8 /Filter /FlateDecode",
                ))
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(kids), len(kids))
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n%s\nendobj\n" % (i, obj))
    start = len(data)
    data.extend(b"xref\n0 %d\n0000000000 65535 f \n" % (len(offsets) + 1))
    for offset in offsets:
        data.extend(b"%010d 00000 n \n" % offset)
    data.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(offsets) + 1, start))
    path.write_bytes(data)


class _Renderer(PageRenderer):
    def __init__(self, skipped=()):
        self.skipped = skipped
        self.pages_seen = []

    def render(self, file_path, page_num):
        self.pages_seen.append(page_num)
        if page_num in self.skipped:
            return None
        with pypdfium2.PdfDocument(file_path) as pdf:
            with closing(pdf[page_num - 1]) as page:
                with closing(page.render(scale=1)) as bitmap:
                    return bitmap.to_pil().convert("RGB")


def _intake(renderer, ocr=None, detector=None):
    ocr = ocr if ocr is not None else MagicMock()
    ocr.ocr_page.side_effect = ocr.image_to_text
    status = DocumentStatusClassifier()
    status.signature_detector = detector
    return DocumentIntake(
        text_extractor=TextExtractor(ocr_backend=ocr, page_renderer=renderer),
        date_extractor=MagicMock(),
        status_classifier=status,
    )


@pytest.mark.parametrize("split_fields", [False, True])
def test_invoice_evidence_cannot_use_a_field_from_the_next_pdf_page(tmp_path, monkeypatch, split_fields):
    monkeypatch.setattr(Config, "_instance", replace(Config.get(), SMALL_LM_ENABLED=False))
    heading = ["Tax Invoice", "Invoice number: FD-81"]
    amount = "Amount due: $18.00"
    pages = [(heading, None), ([amount], None)] if split_fields else [(heading + [amount], None)]
    path = tmp_path / "NDA.pdf"
    _write_pdf(path, pages)
    ocr = MagicMock()
    ocr.image_to_text.return_value = ""

    record = _intake(_Renderer(), ocr).analyze(str(path))

    assert record.error is None
    assert amount in record.text_content
    if split_fields:
        assert record.doc_type == "NDA"
        assert record.type_evidence.trace() == {
            "state": "insufficient", "source_heading": None, "source_span": None,
        }
    else:
        assert record.doc_type == "CONTRACT"
        assert record.type_evidence.trace() == {
            "state": "unsupported", "source_heading": "Tax Invoice", "source_span": "\n".join(heading + [amount]),
        }


def _visual(page, confidence, field=0):
    y = 80 + 35 * field
    return {"page": page, "confidence": confidence, "bbox": [75, y-16, 127, y+3], "source": "rfdetr"}


def _mark(confidence, field=0):
    y = 80 + 35 * field
    return Detection(confidence, (75, y-16, 127, y+3))


def _detector(pages):
    """Inspect every rendered page; `pages` maps one-based page numbers to their detections."""
    detector = MagicMock()
    detector.detect.side_effect = lambda images: {n: tuple(pages.get(n, ())) for n in images}
    return detector


@pytest.mark.parametrize("layer", [[BATES], [BATES, "", "", "", "", "1"]])
def test_mixed_pdf_uses_native_body_and_reuses_scan_render(tmp_path, monkeypatch, layer):
    path = tmp_path / "mixed.pdf"
    _write_pdf(path, [([NATIVE], None), (layer, (192, SCAN))], marks={2: 1})
    real_open = MagicMock(wraps=pdfplumber.open)
    monkeypatch.setattr(pdfplumber, "open", real_open)
    ocr = MagicMock()
    ocr.image_to_text.side_effect = lambda image: SCAN if image.getpixel((1, 319))[0] == 192 else "wrong page"
    detector = _detector({2: [_mark(0.84)]})
    renderer = _Renderer()
    intake = _intake(renderer, ocr, detector)

    record = intake.analyze(str(path))

    assert record.error is None
    assert record.text_content == f"{NATIVE}\n{SCAN}"
    assert record.status == "final"
    assert record.signature_analysis["detections"] == [_visual(1, 0.84)]
    assert sorted(renderer.pages_seen) == [1, 2]
    ocr.image_to_text.assert_called_once()
    detector.detect.assert_called_once()
    real_open.assert_called_once_with(str(path))


def test_render_failure_does_not_shift_page_ids_or_discard_late_evidence(tmp_path):
    path = tmp_path / "continued.pdf"
    _write_pdf(path, [([NATIVE], None)] * 7, marks={3: 6, 7: 1})
    detector = _detector({3: [_mark(0.54, field) for field in range(6)], 7: [_mark(0.86)]})
    renderer = _Renderer(skipped=(4,))
    record = _intake(renderer, detector=detector).analyze(str(path))

    assert (record.error, record.status) == (None, "final")
    assert renderer.pages_seen == [3, 4, 5, 6, 7]
    detector.detect.assert_called_once()
    assert record.signature_analysis["signature_count"] == 7
    visible = record.signature_analysis["detections"]
    assert len(visible) == 5
    assert visible[-1] == _visual(6, 0.86)
    assert record.signature_analysis["detection_pages"] == [2, 6]
    assert record.signature_analysis["confidence"] == "high"
    assert record.signature_analysis["review_required"] is False


def test_replaced_pdf_at_same_path_uses_current_ocr_and_marks(tmp_path):
    path = tmp_path / "upload.pdf"
    replacement = tmp_path / "replacement.pdf"
    texts = {176: "First packet records a temporary license.", 224: "Second packet concerns renewal terms."}
    _write_pdf(path, [([], (176, texts[176]))], marks={1: 1})
    _write_pdf(replacement, [([], (224, texts[224]))])
    ocr = MagicMock()
    ocr.image_to_text.side_effect = lambda image: texts[image.getpixel((1, 319))[0]]
    detector = MagicMock()
    detector.detect.side_effect = lambda images: {
        n: (_mark(0.85),) if image.getpixel((1, 319))[0] == 176 else () for n, image in images.items()
    }
    intake = _intake(_Renderer(), ocr, detector)

    first = intake.analyze(str(path))
    replacement.replace(path)
    second = intake.analyze(str(path))

    assert (first.error, first.text_content, first.status) == (None, texts[176], "final")
    assert (second.error, second.text_content, second.status) == (None, texts[224], "supporting")


@pytest.mark.parametrize("signed", [False, True])
def test_one_visual_mark_below_count_floor_and_independent_electronic_signature(tmp_path, monkeypatch, signed):
    monkeypatch.setattr(Config, "_instance", Config(MIN_VISUAL_SIGNATURES_FOR_FINAL=2))
    path = tmp_path / "below_minimum.pdf"
    lines = [NATIVE, "By: /s/ Dana Wells" if signed else "Execution date: ____________"]
    _write_pdf(path, [(lines, None)], marks={1: 1})
    detector = _detector({1: [_mark(0.81)]})

    record = _intake(_Renderer(), detector=detector).analyze(str(path))

    assert (record.error, record.status) == (None, "final" if signed else "supporting")
    assert record.signature_analysis["has_signatures"] is True
    assert record.signature_analysis["is_final"] is signed
    assert record.signature_analysis["signatures_found"] == (["By: /s/ Dana Wells"] if signed else [])
    assert record.signature_analysis["review_required"] is not signed
    assert record.signature_analysis["detections"] == [_visual(0, 0.81)]
    detector.detect.assert_called_once()


def test_middle_execution_fields_before_long_schedules_get_visual_inspection(tmp_path):
    path = tmp_path / "schedules.pdf"
    _write_pdf(path, [([NATIVE], None)] * 11, marks={4: 1})
    detector = _detector({4: [_mark(0.89)]})
    renderer = _Renderer()
    record = _intake(renderer, detector=detector).analyze(str(path))
    assert record.status == "final"
    assert record.signature_analysis["detection_pages"] == [3]
    assert renderer.pages_seen == [4, 7, 8, 9, 10, 11]


def test_middle_scanned_pages_without_text_preclude_complete_negative(tmp_path):
    path = tmp_path / "scanned-schedules.pdf"
    _write_pdf(path, [([NATIVE], None)] * 2 + [([], (255, SCAN))] + [([NATIVE], None)] * 5)
    detector = _detector({})
    ocr = MagicMock()
    ocr.image_to_text.return_value = SCAN
    record = _intake(_Renderer(), detector=detector, ocr=ocr).analyze(str(path))
    assert record.status == "supporting"
    assert record.signature_analysis["review_required"]
    assert record.signature_analysis["unsearched_page_count"] == 1


@pytest.mark.parametrize("ocr_available", [False, True])
def test_extract_from_pdf_falls_back_to_short_native_body_but_not_bates_stamp(tmp_path, ocr_available):
    path = tmp_path / "short_body.pdf"
    short = "Effective date: 2024-01-10"
    _write_pdf(path, [([short], None), ([BATES], (192, SCAN))])
    ocr = MagicMock()
    ocr.is_available.return_value = ocr_available
    ocr.image_to_text.side_effect = RuntimeError("OCR engine failed")
    extractor = TextExtractor(ocr_backend=ocr, page_renderer=_Renderer())

    assert extractor.extract_from_pdf(str(path)) == short
    intake = _intake(_Renderer(), ocr=ocr)
    assert intake.analyze(str(path)).text_content == short


def test_searchable_scan_with_text_across_body_uses_its_text_layer(tmp_path):
    path = tmp_path / "searchable.pdf"
    lines = [BATES, "", "", "", "", NATIVE, SCAN]
    _write_pdf(path, [(lines, (192, SCAN))])
    ocr = MagicMock()
    ocr.image_to_text.return_value = "unrelated fallback"
    record = _intake(_Renderer(), ocr=ocr).analyze(str(path))
    assert NATIVE in record.text_content and SCAN in record.text_content
    ocr.image_to_text.assert_not_called()


def test_intake_preserves_short_selectable_date_when_page_render_fails(tmp_path):
    path = tmp_path / "date_only.pdf"
    date_line = "Effective date: 2026-10-19"
    _write_pdf(path, [([date_line], None)])
    record = _intake(_Renderer(skipped=(1,))).analyze(str(path))
    assert record.error is None
    assert record.text_content == date_line


def test_scanned_archive_header_and_page_number_do_not_replace_body_text(tmp_path):
    path = tmp_path / "archive-cover.pdf"
    header = "ARCHIVE CONTROL NUMBER 7391 FOR THE CENTRAL RECORDS OFFICE COVER SHEET"
    body = "Effective date: October 19, 2026"
    _write_pdf(path, [([header, "", "", "", "", "1"], (255, body))])
    ocr = MagicMock()
    ocr.image_to_text.return_value = body
    record = _intake(_Renderer(), ocr=ocr).analyze(str(path))
    assert record.error is None
    assert body in record.text_content
    assert header not in record.text_content
    ocr.image_to_text.assert_called_once()


def test_failed_ocr_does_not_erase_selectable_contract_terms_over_a_decorative_image(tmp_path):
    path = tmp_path / "letterhead.pdf"
    date_line = "Effective date: October 19, 2026"
    _write_pdf(path, [([BATES, date_line], (255, ""))])
    ocr = MagicMock()
    ocr.image_to_text.return_value = ""
    record = _intake(_Renderer(), ocr=ocr).analyze(str(path))
    assert record.text_content.splitlines() == [BATES, date_line]


def test_middle_scan_with_a_bates_stamp_is_not_a_verified_unsigned_page(tmp_path):
    from orin.config import Config

    path = tmp_path / "binder.pdf"
    cfg = Config.get()
    front = [([NATIVE], None)] * cfg.SMALL_LM_INITIAL_PAGES
    tail = [([NATIVE], None)] * cfg.SIGNATURE_PAGES
    _write_pdf(path, front + [([BATES], (192, SCAN))] + tail)
    detector = _detector({})
    intake = _intake(_Renderer(), MagicMock(), detector)
    with intake.text_extractor.page_session(str(path)) as pages:
        status, evidence = intake.status_classifier.analyze_signatures("", page_session=pages)
    assert status == "supporting"
    assert evidence["unsearched_page_count"] == 1
    assert evidence["review_required"]


def test_missing_visual_detector_cannot_mark_a_pdf_as_checked(tmp_path):
    path = tmp_path / "uninspected.pdf"
    _write_pdf(path, [([NATIVE], None)])
    intake = _intake(_Renderer(), MagicMock(), None)
    result = intake.analyze(str(path))
    assert result.status == "supporting"
    assert result.signature_analysis["unsearched_page_count"] == 1
    assert result.signature_analysis["review_required"]


@pytest.mark.parametrize("placement,heading,ruled,expected", [
    ("field", "Agreement Execution", True, "final"),
    ("middle", "Agreement Execution:", True, "final"),
    ("rule_only", "Agreement Execution", True, "supporting"),
    ("left_logo", "Agreement Execution", True, "supporting"),
    ("right_column", "Agreement Execution", True, "supporting"),
    ("field", "Routing checklist", True, "supporting"),
    ("admin", "Agreement Execution", True, "supporting"),
    ("body", "Agreement Execution", True, "supporting"),
    ("field", "Agreement Execution", False, "supporting"),
])
def test_execution_section_binds_only_its_own_entry_space(tmp_path, placement, heading, ruled, expected):
    path = tmp_path / "packet.pdf"
    contents = f"BT /F0 11 Tf 88 220 Td ({heading}) Tj ET\n".encode()
    contents += b"BT /F0 10 Tf 88 201 Td (The parties accept these terms.) Tj ET\n"
    contents += b"BT /F0 11 Tf 286 143 Td (Internal use only) Tj ET\n"
    if placement == "admin":
        contents += b"BT /F0 10 Tf 88 160 Td (Routing initials) Tj ET\n"
    if ruled:
        contents += b"88 120 m 440 120 l S\n"
    x, y = {"left_logo": (20, 130), "right_column": (296, 124), "body": (98, 170)}.get(placement, (98, 124))
    if placement != "rule_only":
        contents += f"q 1.5 w {x} {y} m {x+8} {y+18} {x+20} {y-2} {x+36} {y+5} c S Q\n".encode()
    page = 4 if placement == "middle" else 1
    _write_pdf(path, [([NATIVE], None)] * (10 if placement == "middle" else 1), page_content={page: contents})
    box = [x-2, 320-y-19, x+38, 320-y+5] if placement != "rule_only" else [87, 196, 442, 204]
    detector = _detector({page: [Detection(.9, tuple(box))]})

    record = _intake(_Renderer(), detector=detector).analyze(str(path))

    assert record.error is None and record.status == expected
    published = [{"page": page-1, "confidence": .9, "bbox": box, "source": "rfdetr"}]
    assert record.signature_analysis["detections"] == (published if expected == "final" else [])
    if expected == "supporting" and placement != "rule_only":
        assert record.signature_analysis["review_required"]
