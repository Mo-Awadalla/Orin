"""Generate distinct nonbinding layout controls with existing public-domain ink assets."""
import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path

from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

W, H = 612, 792
CASES = (
    ('novel-01', 'Acorn Valley Equipment', 'ink', 'austen', 'named', 'columns', False),
    ('novel-02', 'Linden Arc Services Ltd.', 'ink', 'malot', 'ruled', 'stacked', True),
    ('novel-03', 'Willow Gauge Corporation', 'none', 'hawthorne', 'admin', 'columns', False),
    ('novel-04', 'Cedar Metric Logistics', 'none', 'austen', 'other_column', 'stacked', True),
    ('novel-05', None, 'none', None, 'blank', 'mutual', False),
    ('novel-06', 'Grove Rail Components', 'electronic', None, 'named', 'columns', False),
)


def generate(root, fixtures):
    root.mkdir(exist_ok=True)
    source = importlib.util.spec_from_file_location('specimen_source', fixtures / 'generate.py')
    gallery = importlib.util.module_from_spec(source)
    source.loader.exec_module(gallery)
    manifest = []
    for key, vendor, kind, ink, block, party, raster in CASES:
        stem = hashlib.sha256(f'orin-layout-test-{key}'.encode()).hexdigest()[:24] + '.pdf'
        path = root / stem
        pdf = io.BytesIO()
        page = canvas.Canvas(pdf, pagesize=(W, H), invariant=1)
        page.setTitle('Fictional, nonbinding layout test')

        def text(x, y, value):
            gallery.text(page, x, y, value)

        text(45, 746, 'FICTIONAL NONBINDING LAYOUT TEST. NO REAL ENDORSEMENT.')
        text(45, 710, 'Supply and Logistics Order ' + key)
        text(45, 690, 'This form specifies handling and delivery for an imaginary transaction.')
        if party == 'columns':
            text(45, 649, 'BUYER')
            text(45, 629, 'Quartz Park Research')
            text(310, 649, 'SUPPLIER')
            text(310, 629, vendor)
        elif party == 'stacked':
            text(45, 649, 'Customer: Quartz Park Research')
            text(45, 613, 'Provider:')
            text(45, 590, vendor)
        else:
            text(45, 649, 'Party A: Jasper Forms Ltd.')
            text(45, 629, 'Party B: Granite Robotics LLC')
            text(45, 606, 'Both parties retain independent obligations. No vendor is identified.')
        text(45, 548, 'Shipment Prepared for Exercise Only')
        text(45, 528, 'The quantity and schedule shown are test values and are not binding.')
        page.rect(45, 434, 510, 72)
        text(53, 487, 'Quantity')
        text(53, 454, '42 pieces')
        text(350, 487, 'Internal Routing')
        if block == 'admin':
            text(350, 454, 'Checked by:')
        if block in ('ruled', 'other_column'):
            text(45, 357, 'EXECUTION')
        elif block in ('named', 'blank') or block == 'admin':
            text(45, 287, 'Signature:')
        if block in ('ruled', 'other_column'):
            page.line(45, 240, 275, 240)
        elif kind != 'electronic':
            page.line(45, 243, 275, 243)
        if block == 'other_column':
            page.line(294, 361, 294, 180)
            text(325, 351, 'Dispatch Control')
            text(325, 336, 'Preflight initials only')
            page.line(325, 240, 555, 240)
        boxes = []
        if ink:
            image, _ = gallery.ink_image(ink)
            width = 144
            height = min(55, width * image.height / image.width)
            x, y = (380, 437) if block == 'admin' else (340, 245) if block == 'other_column' else (55, 246)
            page.drawImage(ImageReader(image), x, y, width=width, height=height)
            if kind == 'ink':
                boxes.append({'page': 1, 'bbox': [x / W, (H - y - height) / H, (x + width) / W, (H - y) / H]})
        if kind == 'electronic':
            text(52, 258, '/s/ Jordan Marble')
        page.save()
        if raster:
            import pypdfium2 as pdfium
            original = pdfium.PdfDocument(pdf.getvalue())
            bitmap = original[0].render(scale=1.6).to_pil()
            flat = canvas.Canvas(str(path), pagesize=(W, H), invariant=1)
            flat.drawImage(ImageReader(bitmap), 0, 0, width=W, height=H)
            flat.save()
            original.close()
        else:
            path.write_bytes(pdf.getvalue())
        manifest.append({'file': stem, 'source_id': key, 'cohort': 'controlled', 'family': 'logistics_order',
                         'quality': 'lower_scan' if raster else 'native', 'vendor': vendor,
                         'vendor_evidence': f'Source labels {vendor} as supplying party.' if vendor else 'Mutual obligations.',
                         'status': 'supporting' if kind == 'none' else 'final', 'signature_kind': kind,
                         'signature_evidence': 'Typed /s/ Jordan Marble appears on the operative line.' if
                         kind == 'electronic' else f'Layout control: {block}.', 'signature_boxes': boxes,
                         'page_size_pt': [W, H], 'pages': 1, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    (root / 'manifest.json').write_text(json.dumps({'cases': manifest}, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('source', type=Path)
    args = parser.parse_args()
    generate(args.destination, args.source)
