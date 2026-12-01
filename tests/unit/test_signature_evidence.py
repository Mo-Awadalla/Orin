import sys
import types
from unittest.mock import MagicMock

import numpy as np
import pytest
from PIL import Image, ImageDraw

from orin.backends.rfdetr_signature import Detection, RFDETRSignatureBackend
from orin.classifiers import DocumentStatusClassifier
from orin.page_layout import PageWord

INK_BOX = [120, 120, 240, 153]


def _detector(pages):
    """Inspect every rendered page; `pages` maps one-based page numbers to their detections."""
    detector = MagicMock()
    detector.detect.side_effect = lambda images: {n: tuple(pages.get(n, ())) for n in images}
    return detector


@pytest.mark.parametrize('case,status,review', [
    ('ink', 'final', False), ('ink_ocr_guess', 'final', False), ('faint_ink', 'final', False),
    ('weak_ink', 'supporting', True), ('mark_outside', 'supporting', True),
    ('stamp', 'supporting', False), ('printed_name', 'supporting', False),
    ('empty_rule', 'supporting', False), ('empty_rectangle', 'supporting', False), ('speck', 'supporting', False),
])
def test_proposal_requires_independent_ink_in_an_execution_field(case, status, review):
    image = Image.new('L', (500, 320), 255)
    draw = ImageDraw.Draw(image)
    box = [120, 120, 240, 153]
    words = [PageWord('Signature:', .08, .40, .21, .44)]
    if case in ('ink', 'weak_ink', 'ink_ocr_guess', 'mark_outside', 'faint_ink'):
        draw.line([(125, 145), (140, 121), (134, 149), (176, 124), (168, 147), (228, 133)],
                  fill=150 if case == 'faint_ink' else 0, width=3)
        if case == 'faint_ink':
            draw.rectangle((178, 138, 180, 140), fill=0)
        if case == 'ink_ocr_guess':
            words.append(PageWord('Jvr', .25, .38, .46, .47, .21))
        elif case == 'mark_outside':
            words = [PageWord('Signature:', .08, .86, .21, .90)]
    elif case == 'empty_rule':
        draw.line((122, 139, 230, 139), fill=0, width=2)
    elif case == 'empty_rectangle':
        draw.rectangle((122, 121, 238, 151), outline=0, width=2)
    elif case == 'speck':
        draw.rectangle((178, 138, 180, 140), fill=0)
    else:
        text = 'STAMP' if case == 'stamp' else 'Printed Name'
        draw.text((125, 123), text, fill=0)
        x, y, X, Y = draw.textbbox((125, 123), text)
        words.append(PageWord(text, x/500, y/320, X/500, Y/320))
    session = MagicMock(page_count=1)
    session.layout_words.return_value = words
    session.render.return_value = image
    session.text.return_value = 'Signature:'
    classifier = DocumentStatusClassifier()
    classifier.signature_detector = _detector({1: [Detection(.38 if case == 'weak_ink' else .88, tuple(box))]})
    actual, analysis = classifier.analyze_signatures('', page_session=session)
    assert (actual, analysis['review_required']) == (status, review)
    assert [d['bbox'] for d in analysis['detections']] == ([box] if status == 'final' else [])


@pytest.mark.parametrize('ocr_confidence', [.96, .68, .21])
def test_ocr_uncertainty_on_a_typeset_name_cannot_promote_a_blank_field(ocr_confidence):
    image = Image.new('L', (500, 320), 255)
    draw = ImageDraw.Draw(image)
    words = []
    for text, left, confidence in [('Signature:', 24, .97), ('Dara', 120, .96), ('Bell', 154, ocr_confidence)]:
        draw.text((left, 123), text, fill=0)
        x, y, X, Y = draw.textbbox((left, 123), text)
        words.append(PageWord(text, x / 500, y / 320, X / 500, Y / 320, confidence))
    session = MagicMock(page_count=1)
    session.render.return_value = image
    session.layout_words.return_value = words
    session.text.return_value = 'Signature: Dara Bell'
    classifier = DocumentStatusClassifier()
    classifier.signature_detector = _detector({1: [Detection(.90, (119, 118, 186, 143))]})
    status, evidence = classifier.analyze_signatures('', page_session=session)
    assert status == 'supporting' and evidence['review_required']
    assert evidence['detections'] == [] and not evidence['has_signatures']


@pytest.mark.parametrize('text', [
    'electronically signed by Customer.', 'By: /s/\nValerie Grant', 'By: /s/ pending',
    '/s/ to be signed', '/s/ unsigned', '/s/ awaiting execution', '/s/ on file',
    'DocuSigned by:\nSIGNATURE PAGE FOLLOWS', 'This document was electronically signed by\nTo Be Determined',
])
def test_template_has_no_named_electronic_signature(text):
    status, evidence = DocumentStatusClassifier().analyze_signatures(text)
    assert status == 'supporting'
    assert not evidence['has_signatures']


@pytest.mark.parametrize('marker', ['/s/', '//s//', '/s /'])
def test_named_conformed_signature_is_recognized_even_with_export_spacing(marker):
    status, evidence = DocumentStatusClassifier().analyze_signatures(f'By: {marker} Valerie Grant')
    assert status == 'final'
    assert evidence['signatures_found'] == [f'By: {marker} Valerie Grant']


@pytest.mark.parametrize('case,status,review', [
    ('signed', 'final', False), ('blank', 'supporting', False),
    ('unrelated_mark', 'supporting', True), ('unruled', 'supporting', True),
    ('cross_column', 'supporting', True),
    ('named_unruled', 'final', False),
    ('unruled_sentence', 'final', False),
])
def test_attestation_layout_distinguishes_ink_from_unrelated_marks(case, status, review):
    width, height = 500, 320
    image = Image.new('L', (width, height), 255)
    draw = ImageDraw.Draw(image)
    box = [120, 120, 240, 153]
    if case not in ('blank',):
        draw.line([(125, 145), (140, 121), (134, 149), (176, 124), (168, 147), (228, 133)], fill=0, width=3)
    if case not in ('unruled', 'named_unruled', 'unruled_sentence'):
        draw.line((115, 151, 250, 151), fill=0, width=2)
    left = 325 if case == 'cross_column' else 115
    caption = 'Reviewed by:' if case == 'unrelated_mark' else 'On behalf of:'
    if case == 'named_unruled':
        caption = 'On behalf of: Alder Works'
    elif case == 'unruled_sentence':
        caption = 'Signed on behalf of Alder Works'
    words = [
        PageWord(caption, left / width, .51, (left + 70) / width, .54),
        PageWord('Name: Riley Winters', left / width, .56, (left + 95) / width, .59),
        PageWord('Position – Agent', (left + 127) / width, .56, (left + 175) / width, .59),
    ]
    session = MagicMock(page_count=1)
    session.render.return_value = image
    session.layout_words.return_value = words
    session.text.return_value = '\n'.join(word.text for word in words)
    classifier = DocumentStatusClassifier()
    classifier.signature_detector = _detector({1: [Detection(.93, tuple(box))]})
    actual, evidence = classifier.analyze_signatures('', page_session=session)
    assert (actual, evidence['review_required']) == (status, review)
    assert [d['bbox'] for d in evidence['detections']] == ([box] if status == 'final' else [])


@pytest.mark.parametrize('designation,adoption,signed', [
    ('Harbor Trust Representative', 'Electronic signature adopted for this contract.', True),
    ('Harbor Trust Representative', 'Electronic signature may be adopted for this contract.', False),
    ('Harbor Trust Representative', 'Electronic signature not adopted.', False),
    ('Authorized Representative', 'Electronic signature adopted for this contract.', False),
    ('First Last', 'Electronic signature adopted for this contract.', False),
    ('Signer Name', 'Electronic signature adopted for this contract.', False),
])
def test_adopted_electronic_designation_is_not_a_blank_role(designation, adoption, signed):
    marker = f'/s/ {designation}'
    status, evidence = DocumentStatusClassifier().analyze_signatures(f'{marker}\n{adoption}')
    assert (status, evidence['signatures_found']) == (('final', [marker]) if signed else ('supporting', []))


@pytest.mark.parametrize('case,status', [('transparent', 'supporting'), ('ocr_fragment', 'final'),
                                          ('scattered_specks', 'supporting'), ('blank_rules', 'supporting'),
                                          ('speckled_print', 'supporting'), ('visible', 'final')])
def test_only_visible_ink_beyond_typeset_glyphs_proves_execution(case, status):
    image = Image.new('RGBA', (500, 320), 'white')
    draw = ImageDraw.Draw(image)
    box = [120, 120, 240, 153]
    words = [PageWord('Signature:', .05, .40, .19, .44)]
    if case in ('transparent', 'visible', 'ocr_fragment'):
        draw.line([(125, 144), (149, 121), (143, 149), (192, 124), (182, 148), (228, 131)],
                  fill=(0, 0, 0, 0 if case == 'transparent' else 255), width=3)
    if case in ('ocr_fragment', 'speckled_print'):
        draw.text((191, 127), 'ft', fill='black')
        words.append(PageWord('ft', 190/500, 126/320, 204/500, 140/320, .74))
    if case in ('speckled_print', 'scattered_specks'):
        for x in range(122, 235, 6):
            draw.point((x, 121 + (x % 29)), fill='black')
    if case == 'blank_rules':
        draw.line((122, 123, 166, 123), fill='black', width=2)
        draw.line((168, 146, 237, 146), fill='black', width=2)
    session = MagicMock(page_count=1)
    session.layout_words.return_value = words
    session.render.return_value = image
    session.text.return_value = 'Signature:'
    classifier = DocumentStatusClassifier()
    classifier.signature_detector = _detector({1: [Detection(.93, tuple(box))]})
    actual, evidence = classifier.analyze_signatures('', page_session=session)
    published = [{'page': 0, 'confidence': .93, 'bbox': box, 'source': 'rfdetr'}]
    assert (actual, evidence['detections']) == (status, published if status == 'final' else [])


@pytest.mark.parametrize('layout,signed', [('caption_above_rule', True), ('adjacent_fields', True),
                                           ('only_one_field_occupied', False)])
def test_standalone_captions_bind_the_space_on_the_correct_side(layout, signed):
    image = Image.new('L', (500, 320), 255)
    draw = ImageDraw.Draw(image)
    if layout == 'caption_above_rule':
        words = [PageWord('Signature:', .20, .31, .32, .35)]
        draw.line((100, 171, 270, 171), fill=0, width=2)
        box = [100, 121, 218, 167]
    else:
        words = [PageWord('Authorized signature', .20, .52, .34, .56),
                 PageWord('Authorized signature', .52, .52, .66, .56)]
        box = [100, 121, 380, 167]
    for left in ([105, 262] if layout == 'adjacent_fields' else [105]):
        draw.line([(left, 152), (left + 20, 127), (left + 56, 158), (left + 105, 132)], fill=0, width=3)
    session = MagicMock(page_count=1)
    session.render.return_value = image
    session.layout_words.return_value = words
    session.text.return_value = ''
    classifier = DocumentStatusClassifier()
    classifier.signature_detector = _detector({1: [Detection(.93, tuple(box))]})
    status, evidence = classifier.analyze_signatures('', page_session=session)
    assert (status, evidence['has_signatures']) == (('final', True) if signed else ('supporting', False))

@pytest.mark.parametrize('text', [
    'Example signature format:\nFor reference only\n/s/ Jane Smith',
    'Sample Signature\n/s/ Jane Smith',
    'Example Signature\n/s/ Jane Smith',
    'Example signature format:\n1. Signer\n/s/ Jane Smith',
    'Example signature format:\n1. Signer\nSignature: /s/ Jane Smith',
    'Example signature format:\n1. Signer\nName: Jane Smith\n2. Signature\n/s/ Jane Smith',
    '3. Example signature format:\n3.1 Signer\nName: Jane Smith\n3.2 Signature\n/s/ Jane Smith',
    'Sample Certificate of Completion\nStatus: Completed\nSigner: Jane Smith\nSigned: 2025-01-02',
])
def test_illustrative_signature_evidence_cannot_make_a_document_final(text):
    status, evidence = DocumentStatusClassifier().analyze_signatures(text)
    assert status == 'supporting'
    assert not evidence['has_signatures']


def test_example_signature_context_continues_across_pdf_pages():
    session = MagicMock(page_count=2)
    session.text.side_effect = [
        'Example signature format:\nFor reference only',
        '/s/ Jane Smith',
    ]
    status, evidence = DocumentStatusClassifier().analyze_signatures('', page_session=session)
    assert status == 'supporting'
    assert not evidence['has_signatures']


def test_visual_example_signature_context_continues_across_pdf_pages():
    image = Image.new('L', (500, 320), 255)
    draw = ImageDraw.Draw(image)
    draw.line([(125, 145), (140, 121), (134, 149), (176, 124), (168, 147), (228, 133)], fill=0, width=3)
    words = [PageWord('Signature:', .08, .40, .21, .44)]
    session = MagicMock(page_count=2)
    session.text.side_effect = ['Example signature format:', 'Signature:']
    session.layout_words.return_value = words
    session.render.side_effect = [None, image]
    classifier = DocumentStatusClassifier()
    classifier.signature_detector = _detector({2: [Detection(.93, tuple(INK_BOX))]})
    status, evidence = classifier.analyze_signatures('', page_session=session)
    assert status == 'supporting'
    assert not evidence['has_signatures'] and evidence['detections'] == []


def test_operative_signature_after_an_example_remains_evidence():
    text = ('Example signature format:\nFor reference only\n/s/ Jane Smith\n'
            'End of example\n1. Services\nThis agreement is electronically signed by Alice Brown')
    status, evidence = DocumentStatusClassifier().analyze_signatures(text)
    assert status == 'final'
    assert evidence['signatures_found'] == ['This agreement is electronically signed by Alice Brown']


def test_operative_signature_on_a_later_pdf_page_survives_sample_scope():
    session = MagicMock(page_count=2)
    session.text.side_effect = [
        '3. Example signature format:\nFor reference only',
        '4. Services\nThis agreement is electronically signed by Alice Brown',
    ]
    status, evidence = DocumentStatusClassifier().analyze_signatures('', page_session=session)
    assert status == 'final'
    assert evidence['signatures_found'] == ['This agreement is electronically signed by Alice Brown']

def test_visual_ink_in_an_illustrative_signature_block_is_not_final():
    image = Image.new('L', (500, 320), 255)
    draw = ImageDraw.Draw(image)
    draw.line([(125, 145), (140, 121), (134, 149), (176, 124), (168, 147), (228, 133)], fill=0, width=3)
    words = [
        PageWord('Example signature format:', .08, .12, .45, .16),
        PageWord('Signature:', .08, .40, .21, .44),
    ]
    session = MagicMock(page_count=1)
    session.layout_words.return_value = words
    session.render.return_value = image
    session.text.return_value = 'Example signature format:\nSignature:'
    classifier = DocumentStatusClassifier()
    classifier.signature_detector = _detector({1: [Detection(.93, tuple(INK_BOX))]})
    status, evidence = classifier.analyze_signatures('', page_session=session)
    assert status == 'supporting'
    assert not evidence['has_signatures'] and evidence['detections'] == []


def test_party_name_at_start_of_line_does_not_open_an_example_section():
    text = 'SIGNATURE PAGE\nExample Customer Corporation\n/s/ Alice Brown'
    status, evidence = DocumentStatusClassifier().analyze_signatures(text)
    assert status == 'final'
    assert evidence['signatures_found'] == ['/s/ Alice Brown']


class _Predictions:
    """The box and confidence arrays RF-DETR predicts for one rendered page."""

    def __init__(self, *found, confidence=None):
        self.xyxy = np.array([box for box, _ in found], dtype=float).reshape(-1, 4)
        self.confidence = np.array([c for _, c in found] if confidence is None else confidence, dtype=float)

    def __len__(self):
        return len(self.xyxy)


def _rfdetr(monkeypatch, tmp_path, predict):
    model = MagicMock()
    model.predict.side_effect = predict
    rfdetr = types.ModuleType('rfdetr')
    rfdetr.from_checkpoint = lambda path: model
    monkeypatch.setitem(sys.modules, 'rfdetr', rfdetr)
    checkpoint = tmp_path / 'checkpoint.pth'
    checkpoint.touch()
    return RFDETRSignatureBackend(str(checkpoint))


def test_rfdetr_returns_only_pages_whose_inference_completed(monkeypatch, tmp_path):
    ink = ((120.004, 120, 240, 153.456), .93119)
    outcomes = {
        2: _Predictions(),
        3: RuntimeError('controlled inference failure'),
        4: None,
        5: _Predictions(ink, ink, confidence=[.9]),
        6: _Predictions(ink, ink),
    }

    def predict(page, **_):
        if isinstance(outcomes[page], Exception):
            raise outcomes[page]
        return outcomes[page]

    backend = _rfdetr(monkeypatch, tmp_path, predict)
    found = Detection(.9312, (120.0, 120.0, 240.0, 153.46))
    assert backend.detect({n: n for n in outcomes}) == {2: (), 6: (found, found)}
    assert RFDETRSignatureBackend(str(tmp_path / 'missing.pth')).detect({1: Image.new('L', (5, 5))}) == {}


@pytest.mark.parametrize('outcomes,text,status,inspected', [
    (['failed'], 'Signature:', 'supporting', []),
    (['blank'], 'Signature:', 'supporting', [0]),
    (['failed', 'blank'], 'Signature:', 'supporting', [1]),
    (['failed', 'ink'], 'Signature:', 'final', [1]),
    (['failed'], 'By: /s/ Valerie Grant', 'final', []),
])
def test_failed_inference_is_unsearched_not_a_checked_blank(monkeypatch, tmp_path, outcomes, text, status, inspected):
    images = {n: Image.new('L', (500, 320), 255) for n in range(1, len(outcomes) + 1)}
    for n, outcome in enumerate(outcomes, 1):
        if outcome == 'ink':
            ImageDraw.Draw(images[n]).line(
                [(125, 145), (140, 121), (134, 149), (176, 124), (168, 147), (228, 133)], fill=0, width=3)

    def predict(image, **_):
        outcome = next(outcomes[n - 1] for n, rendered in images.items() if rendered is image)
        if outcome == 'failed':
            raise RuntimeError('controlled inference failure')
        return _Predictions((INK_BOX, .88)) if outcome == 'ink' else _Predictions()

    session = MagicMock(page_count=len(outcomes))
    session.render.side_effect = images.get
    session.layout_words.return_value = [PageWord('Signature:', .08, .40, .21, .44)]
    session.text.return_value = text
    classifier = DocumentStatusClassifier()
    classifier.signature_detector = _rfdetr(monkeypatch, tmp_path, predict)

    actual, evidence = classifier.analyze_signatures('', page_session=session)

    assert (actual, evidence['visual_pages_inspected']) == (status, inspected)
    assert evidence['unsearched_page_count'] == outcomes.count('failed')
    assert evidence['review_required'] is (status == 'supporting' and 'failed' in outcomes)
    assert evidence['detections'] == [
        {'page': n - 1, 'confidence': .88, 'bbox': INK_BOX, 'source': 'rfdetr'}
        for n, outcome in enumerate(outcomes, 1) if outcome == 'ink'
    ]
