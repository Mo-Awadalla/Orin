from contextlib import closing

import pypdfium2
from PIL import Image

from orin.backends.tesseract import TesseractOCRBackend
from orin.extractors import PageRenderer, TextExtractor
from orin.page_layout import PageWord


def test_page_word_uses_the_visible_frame_and_rejects_an_invisible_token():
    frame = (10, 20, 110, 220)
    assert PageWord.in_frame('Seller', (5, 40, 45, 60), frame) == PageWord('Seller', 0, .1, .35, .2)
    assert PageWord.in_frame('outside', (112, 50, 150, 80), frame) is None


def test_scanned_text_and_layout_locate_the_same_printed_words(tmp_path):
    from PIL import ImageDraw, ImageFont

    font = ImageFont.load_default(size=40)
    image = Image.new('RGB', (900, 500), 'white')
    draw = ImageDraw.Draw(image)
    draw.text((80, 80), 'Seller: Tidewater', font=font, fill='black')
    draw.text((480, 300), 'Buyer: Eastbank', font=font, fill='black')
    path = tmp_path / 'scan.pdf'
    image.save(path, 'PDF', resolution=100)

    class Renderer(PageRenderer):
        def render(self, file_path, page_num):
            with pypdfium2.PdfDocument(file_path) as doc, closing(doc[page_num - 1]) as page:
                with closing(page.render(scale=2)) as bitmap:
                    return bitmap.to_pil().convert('RGB')

    with TextExtractor(ocr_backend=TesseractOCRBackend(), page_renderer=Renderer()).page_session(str(path)) as pages:
        assert 'Tidewater' in pages.text(1)
        words = {w.text.rstrip(':').casefold(): w for w in pages.layout_words(1)}
    assert words['seller'].x1 < words['buyer'].x0
    assert words['seller'].bottom < words['buyer'].top
    assert .07 < words['seller'].x0 < .12 and .50 < words['buyer'].x0 < .60


def test_native_word_positions_do_not_require_a_renderer(tmp_path):
    from tests.integration.test_pdf_intake import _write_pdf

    path = tmp_path / 'native.pdf'
    _write_pdf(path, [(['Supplier: Golden Maple LLC', 'Buyer: Spring Transit Inc.'], None)])

    class NoRender(PageRenderer):
        def render(self, file_path, page_num):
            raise AssertionError('Native role labels must not require an image')

    with TextExtractor(page_renderer=NoRender()).page_session(str(path)) as pages:
        words = {w.text: w for w in pages.layout_words(1)}
    assert words['Supplier:'].bottom < words['Buyer:'].top
    assert words['Golden'].x0 > words['Supplier:'].x0
    assert words['Supplier:'].confidence is None
