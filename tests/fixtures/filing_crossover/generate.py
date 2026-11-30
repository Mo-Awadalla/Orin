#!/usr/bin/env python3
"""Generate a separately sealed fictional crossover set. Requires ReportLab and Pillow."""
import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent
SIZE = (612, 792)
SOURCES = {
    'austen': ('austen.png', 'Jane Austen'),
    'malot': ('malot.png', 'Hector Malot'),
    'hawthorne': ('hawthorne.jpg', 'Nathaniel Hawthorne'),
}
CASES = [
    dict(file='7f19d2.pdf', family='purchase_order', quality='born_digital', vendor='Zelvori Kestune Materials', buyer='Orivela Fenwick Archive', item='acid-free folios', amount='240 folios', kind='none', letter='Harbor Kite Festival', layout='columns', initials=True),
    dict(file='2ac640.pdf', family='service_quote', quality='mixed_weak_raster', vendor='Qavirel Mossune Services', buyer='Elvuno Cerith Library', item='microfilm cleaning', amount='12 reels', kind='none', letter='Amber Meteor Choir', layout='stacked', raster=True),
    dict(file='96bd31.pdf', family='supply_agreement', quality='born_digital', vendor='Pevruna Talwick Timber', buyer='Yoseli Bremark Museum', item='display plinth timber', amount='18 planks', kind='ink', source='austen', letter='Winter Lantern Society', layout='columns', pages=2),
    dict(file='a741fe.pdf', family='equipment_order', quality='mixed_weak_raster', vendor='Dovekri Tansel Instruments', buyer='Urevani Quilford Conservatory', item='humidity gauges', amount='9 units', kind='ink', source='malot', letter='Blue Orchard Astronomy Club', layout='right', raster=True),
    dict(file='bf028c.pdf', family='freight_booking', quality='rotated_layout', vendor='Wexuni Parvale Carriers', buyer='Ismora Lethwick Gallery', item='boxed sculpture transport', amount='3 crates', kind='ink', source='hawthorne', letter='Midsummer Paper Theatre', layout='rotated', pages=2),
    dict(file='c813ae.pdf', family='maintenance_acceptance', quality='born_digital', vendor='Jorvani Pellune Repairs', buyer='Emwicket Solari Observatory', item='dome seal maintenance', amount='one visit', kind='electronic', letter='Silver Thistle Reading Circle', layout='right'),
]

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def text(c, x, y, s, size=11, font='Helvetica'):
    c.setFont(font, size)
    c.drawString(x, y, s)

def top(c, case, page):
    text(c, 40, 754, case['letter'].upper(), 13, 'Helvetica-Bold')
    text(c, 40, 738, 'Community letterhead only; not a party to this exercise.', 9)
    text(c, 40, 719, 'FICTIONAL TRAINING SPECIMEN / NONBINDING', 12, 'Helvetica-Bold')
    text(c, 40, 702, f"{case['family'].replace('_', ' ').upper()}  |  page {page}", 11, 'Helvetica-Bold')
    c.line(40, 692, 570, 692)

def parties(c, case):
    buyer, vendor = case['buyer'], case['vendor']
    if case['layout'] == 'columns':
        text(c, 45, 655, 'BUYER / CLIENT', 10, 'Helvetica-Bold')
        text(c, 45, 635, buyer)
        text(c, 315, 655, 'SUPPLIER / VENDOR', 10, 'Helvetica-Bold')
        text(c, 315, 635, vendor)
    elif case['layout'] == 'right':
        text(c, 45, 655, f'Customer: {buyer}')
        text(c, 315, 625, 'SUPPLYING PARTY', 10, 'Helvetica-Bold')
        text(c, 315, 607, vendor)
    elif case['layout'] == 'rotated':
        text(c, 45, 655, f'Requesting client: {buyer}')
        c.saveState(); c.translate(545, 355); c.rotate(90)
        text(c, 0, 0, f'CONTRACTED CARRIER: {vendor}', 11, 'Helvetica-Bold')
        c.restoreState()
    else:
        text(c, 45, 657, f'Ordered by: {buyer}')
        text(c, 45, 627, f'Quoted service provider: {vendor}')

def table(c, case):
    if case.get('raster'):
        im = Image.new('RGB', (440, 80), 'white')
        d = ImageDraw.Draw(im)
        d.rectangle((0, 0, 439, 79), outline='#808080', width=1)
        d.line((0, 25, 439, 25), fill='#999999')
        d.text((9, 7), 'DESCRIPTION                              QUANTITY', fill='#757575')
        d.text((9, 43), f"{case['item']}                         {case['amount']}", fill='#777777')
        im = ImageEnhance.Contrast(im).enhance(.72)
        c.drawImage(ImageReader(im), 47, 466, width=500, height=91)
    else:
        c.rect(45, 475, 510, 80)
        c.line(45, 529, 555, 529)
        text(c, 55, 538, 'DESCRIPTION', 10, 'Helvetica-Bold')
        text(c, 420, 538, 'QUANTITY', 10, 'Helvetica-Bold')
        text(c, 55, 501, case['item'])
        text(c, 420, 501, case['amount'])
    if case.get('initials'):
        text(c, 47, 449, 'Witnessed admin check: initials ML  |  rows counted only', 10, 'Helvetica-Oblique')

def ink_image(source):
    path = ROOT / 'sources' / SOURCES[source][0]
    original = Image.open(path).convert('RGBA')
    white = Image.new('RGBA', original.size, 'white')
    gray = Image.alpha_composite(white, original).convert('L')
    # Include real dark ink while excluding paper and near-white JPEG artifacts.
    mask = gray.point(lambda n: 255 if n < 190 else 0)
    box = mask.getbbox()
    if box is None:
        raise ValueError(f'no ink in {path}')
    cropped = gray.crop(box)
    return cropped, box

def execution(c, case, page):
    text(c, 46, 350, 'EXERCISE EXECUTION', 11, 'Helvetica-Bold')
    text(c, 46, 331, 'Imaginary transaction. No real agreement or authorization.', 10)
    if case['kind'] == 'ink':
        image, crop = ink_image(case['source'])
        width = 180
        height = min(65, width * image.height / image.width)
        width = height * image.width / image.height
        x, y = 55, 246
        c.drawImage(ImageReader(image), x, y, width=width, height=height)
        text(c, 260, 270, 'HISTORICAL FACSIMILE / SPECIMEN', 9, 'Helvetica-Bold')
        text(c, 260, 254, SOURCES[case['source']][1] + ' (historical sample)', 9)
        c.line(48, 238, 555, 238)
        text(c, 48, 220, 'Sample mark used only to simulate execution.', 9)
        return [{'page': page, 'bbox': [round(x/612, 6), round((792-y-height)/792, 6), round((x+width)/612, 6), round((792-y)/792, 6)]}], crop
    if case['kind'] == 'electronic':
        text(c, 55, 266, '/s/ Fictional Exercise Signatory', 13, 'Helvetica-Oblique')
        text(c, 55, 245, 'Electronic signature adopted for this fictional exercise.', 10)
    else:
        c.line(55, 260, 330, 260)
        text(c, 55, 243, 'Execution signature (blank)', 10)
    return [], None

def generate(case, output):
    path = output / case['file']
    pages = case.get('pages', 1)
    c = canvas.Canvas(str(path), pagesize=SIZE, invariant=1, pageCompression=1)
    c.setTitle('Fictional nonbinding transaction exercise')
    top(c, case, 1)
    if case['family'] == 'freight_booking':
        text(c, 45, 655, 'ROUTE INSTRUCTIONS AND CRATE INVENTORY', 12, 'Helvetica-Bold')
        text(c, 45, 628, 'Training shipment only. The fictional carrier appears on page 2.')
        table(c, case)
    else:
        parties(c, case); table(c, case)
    if pages == 2:
        c.showPage(); top(c, case, 2)
        if case['family'] == 'freight_booking':
            parties(c, case); table(c, case)
        else:
            text(c, 45, 655, 'EXECUTION SCHEDULE', 12, 'Helvetica-Bold')
            text(c, 45, 631, f"Supplier: {case['vendor']}")
    boxes, crop = execution(c, case, pages)
    c.save()
    evidence = f"{case['vendor']} appears as " + {'columns':'SUPPLIER / VENDOR', 'right':'SUPPLYING PARTY', 'rotated':'CONTRACTED CARRIER', 'stacked':'Quoted service provider'}[case['layout']]
    if case['kind'] == 'ink':
        sig_evidence = f"Historical {SOURCES[case['source']][1]} ink facsimile marked SPECIMEN on page {pages}; not a real transaction."
    elif case['kind'] == 'electronic':
        sig_evidence = 'Typed /s/ Fictional Exercise Signatory appears on page 1 as an electronic signature for the fictional exercise.'
    else:
        sig_evidence = 'Execution signature line is blank.'
        if case.get('initials'):
            sig_evidence += ' Witnessed administrative initials ML refer only to row counting.'
    record = dict(file=case['file'], source_id='crossover-' + case['file'][:-4], cohort='controlled', family=case['family'], quality=case['quality'], vendor=case['vendor'], vendor_evidence=evidence, status='supporting' if case['kind']=='none' else 'final', signature_kind=case['kind'], signature_evidence=sig_evidence, signature_boxes=boxes, page_size_pt=list(SIZE), sha256=digest(path), pages=pages)
    if crop:
        record['ink_source'] = case['source']
        record['ink_crop_pixels'] = list(crop)
    return record

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=True)
    manifest = output / 'manifest.json'
    if manifest.exists() or any((output / c['file']).exists() for c in CASES):
        raise SystemExit('Refusing to overwrite the sealed set. Generate in a clean directory.')
    records = [generate(case, output) for case in CASES]
    manifest.write_text(json.dumps({'cases': records}, indent=2) + '\n')
    manifest.chmod(0o444)

if __name__ == '__main__':
    main()
