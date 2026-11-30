#!/usr/bin/env python3
"""Build the frozen fictional filing-evidence cohort from its source records."""
import argparse
import hashlib
import io
import json
import random
import re
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageFilter, ImageOps
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parents[1] / 'tests/fixtures/intake_stress/sources'
DATA = HERE / 'controlled_sources.json'
W, H = 612, 792


def sha(data):
    return hashlib.sha256(data).hexdigest()


def make_source_data(dataset, selection):
    documents = [json.loads(line) for line in (dataset / 'documents.jsonl').read_text().splitlines()]
    files = [json.loads(line) for line in (dataset / 'files.jsonl').read_text().splitlines()]
    excluded_files = {x['file'] for x in json.loads(selection.read_text())}
    excluded = {x['doc_id'] for x in files if x['file'] in excluded_files}
    rng = random.Random(481317)
    picked = []
    for kind, count in [('MSA', 14), ('SOW', 14), ('NDA', 13), ('PO', 13), ('AMD', 13), ('LICENSE', 13)]:
        choices = [x for x in documents if x['split'] == 'test' and x['kind'] == kind and x['doc_id'] not in excluded]
        rng.shuffle(choices)
        for x in choices[:count]:
            pdf = pdfium.PdfDocument(dataset / 'digital_src' / (x['doc_id'] + '.pdf'))
            text = '\n'.join(page.get_textpage().get_text_range() for page in pdf)
            lines = text.splitlines()
            by = next((i for i, line in enumerate(lines) if re.match(r'\s*By:\s*_+', line)), len(lines))
            if by < len(lines):
                lines = lines[:max(0, by - 1)]
            x = {k: x[k] for k in ('doc_id', 'kind', 'vendor', 'client', 'title')}
            x['source_text'] = '\n'.join(lines).strip()
            picked.append(x)
    rng.shuffle(picked)
    DATA.write_text(json.dumps(picked, indent=2) + '\n')


def signature_asset(name):
    path = ASSETS / (name + '_autograph.png')
    img = Image.open(path).convert('RGBA')
    # Preserve source strokes while removing the white paper around them.
    pix = img.load()
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = pix[x, y]
            v = min(r, g, b)
            pix[x, y] = (20, 25, 36, min(a, max(0, (250 - v) * 3)))
    box = img.getchannel('A').point(lambda v: 255 if v >= 60 else 0).getbbox()
    return img.crop(box)


def role_clause(row):
    v, c, kind = row['vendor'], row['client'], row['kind']
    return {
        'MSA': f'{v} will provide the contracted professional services to {c}; {c} is the receiving customer.',
        'SOW': f'{v} shall perform the project work and deliver the stated milestones to {c}.',
        'PO': f'{v} is the seller that shall supply the ordered items to {c}, the buyer.',
        'AMD': (f'This amendment changes the fees for services that {v} provides to {c}; '
                'the remaining agreement continues.'),
        'LICENSE': f'{v} grants {c} the right to use the identified software as licensee.',
    }.get(kind)


def wrap(c, text, font, size, width):
    words = text.split()
    lines, line = [], ''
    for word in words:
        candidate = (line + ' ' + word).strip()
        if line and c.stringWidth(candidate, font, size) > width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines


def build_pdf(row, index, quality, kind, out):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H), invariant=1, pageCompression=1)
    page = 1
    font = ['Helvetica', 'Times-Roman', 'Courier'][index % 3]
    size = [9.0, 10.0, 9.5, 10.5][(index // 3) % 4]
    left = [48, 62, 77, 54][index % 4]
    width = W - left - [50, 72, 58][index % 3]
    y = 0
    boxes = []
    def header():
        nonlocal y
        c.setFont('Helvetica-Bold', 7.3)
        c.drawString(left, H - 27, 'FICTIONAL SPECIMEN / NONBINDING / NO ACTUAL ENDORSEMENT')
        c.setStrokeColorRGB(.65, .65, .65)
        c.line(left, H - 33, W - 46, H - 33)
        y = H - 49
    def newpage():
        nonlocal page
        c.showPage()
        page += 1
        header()
    def paragraph(text, bold=False, gap=4):
        nonlocal y
        f = 'Helvetica-Bold' if bold else font
        for line in wrap(c, text, f, size, width):
            if y < 75:
                newpage()
            c.setFont(f, size)
            c.drawString(left, y, line)
            y -= size * 1.28
        y -= gap
    header()
    paragraphs = [x.strip() for x in row['source_text'].splitlines() if x.strip()]
    # Preserve the source transaction and clause combinations, but reflow into independent layouts.
    if index % 3 == 0:
        paragraphs.insert(1, 'Transaction record and contractual terms')
    role = role_clause(row)
    insert = min(6, len(paragraphs))
    if role:
        paragraphs.insert(insert, role)
    split = len(paragraphs) if index % 3 else max(5, len(paragraphs) * 2 // 3)
    def draw_body(part):
        for n, text in enumerate(part):
            paragraph(text, bold=(n == 0 and index % 2 == 0), gap=[2, 3, 5][index % 3])
    draw_body(paragraphs[:split])
    if y < 150:
        newpage()
    y -= 9
    styles = ['Authorization', 'Executed for the parties', 'Acceptance', 'Agreement of the parties', '']
    heading = styles[index % len(styles)]
    if heading:
        paragraph(heading, bold=True, gap=7)
    if y < 110:
        newpage()
    signature_page = page
    # On some layouts the specimen line has no nearby word "signature".
    x = left + [0, 24, 75, 155][(index // 2) % 4]
    if x + 180 > W - 32:
        x = W - 212
    if kind == 'ink':
        markname = ['lincoln', 'washington'][(index // 4) % 2]
        img = signature_asset(markname)
        mark_w = [95, 126, 154, 110, 175][index % 5]
        mark_h = mark_w * img.height / img.width
        mark_h = min(mark_h, 42)
        mark_y = y - 17
        c.drawImage(ImageReader(img), x, mark_y, width=mark_w, height=mark_h, mask='auto')
        boxes.append({'page': page,
                      'bbox': [round(x / W, 6), round((H - mark_y - mark_h) / H, 6),
                               round((x + mark_w) / W, 6), round((H - mark_y) / H, 6)]})
        evidence = (f'Historical {markname} facsimile placed on the fictional operative acceptance line; '
                    'specimen only, not an actual endorsement.')
    elif kind == 'electronic':
        c.setFont('Helvetica', 10)
        c.drawString(x + 4, y - 7, '/s/ Morgan Ellery')
        evidence = 'Typed /s/ Morgan Ellery appears on the operative acceptance line; no handwritten mark is asserted.'
    else:
        evidence = 'The operative acceptance line is blank; printed names and incidental marks are not execution.'
    c.setStrokeColorRGB(.15, .15, .15)
    c.line(x, y - 20, x + 185, y - 20)
    c.setFont('Helvetica', 8)
    label = ['By', 'Authorized representative', 'Accepted by', 'For the party'][index % 4]
    c.drawString(x, y - 31, label + ': ' + row['vendor'])
    c.drawString(x, y - 43, 'Name: Morgan Ellery     Title: Director')
    y -= 65
    if index % 5 == 1:
        c.setFont('Helvetica-Bold', 9)
        c.setFillColorRGB(.55, .18, .18)
        c.drawString(W - 148, H - 65, 'RECEIVED')
        c.setFillColorRGB(0, 0, 0)
    if index % 7 == 2:
        paragraph('Routing initials: ME. This notation is an administrative check, not acceptance.')
        c.setLineWidth(0.9)
        p = c.beginPath()
        p.moveTo(W - 100, y + 8)
        p.curveTo(W - 92, y + 23, W - 90, y - 1, W - 84, y + 12)
        p.lineTo(W - 77, y + 5)
        c.drawPath(p)
    if split < len(paragraphs):
        newpage()
        paragraph('Continued transaction terms', bold=True)
        draw_body(paragraphs[split:])
    c.save()
    raw = buf.getvalue()
    src = pdfium.PdfDocument(raw)
    if quality == 'native':
        out.write_bytes(raw)
    else:
        dest = pdfium.PdfDocument.new()
        for i in range(len(src)):
            raster = quality != 'mixed' or i % 2 == 0
            if not raster:
                dest.import_pages(src, [i])
                continue
            scale = 1.55 if quality == 'lower_scan' else 2.15
            image = src[i].render(scale=scale).to_pil().convert('RGB')
            if quality == 'lower_scan':
                image = ImageOps.autocontrast(image.convert('L'), cutoff=1).convert('RGB')
                image = image.filter(ImageFilter.GaussianBlur(.45))
                jpg = io.BytesIO()
                image.save(jpg, 'JPEG', quality=55)
                jpg.seek(0)
                image = Image.open(jpg)
            ib = io.BytesIO()
            ic = canvas.Canvas(ib, pagesize=(W, H), invariant=1)
            ic.drawImage(ImageReader(image), 0, 0, width=W, height=H)
            if quality == 'mixed':
                ic.setFillColorRGB(1, 1, 1)
                ic.rect(0, H - 33, W, 33, fill=1, stroke=0)
                ic.setFillColorRGB(0, 0, 0)
                ic.setFont('Helvetica-Bold', 7.3)
                ic.drawString(left, H - 27, 'FICTIONAL SPECIMEN / NONBINDING / NO ACTUAL ENDORSEMENT')
            ic.save()
            im_pdf = pdfium.PdfDocument(ib.getvalue())
            dest.import_pages(im_pdf, [0])
        dest.save(out)
        out.write_bytes(stabilize_pdf_metadata(out.read_bytes()))
    return boxes, evidence, len(src), signature_page


def stabilize_pdf_metadata(data):
    """Normalize PDFium's clock and random trailer ID without weakening content hashes."""
    data, dates = re.subn(
        rb"/CreationDate\(D:\d{14}[+-]\d{2}'\d{2}'\)", b"/CreationDate(D:20000101000000+00'00')", data,
    )
    if dates > 1:
        raise ValueError('Unexpected multiple PDF creation dates')
    pattern = rb'/ID\[<([0-9A-Fa-f]{32})><([0-9A-Fa-f]{32})>\]'
    match = re.search(pattern, data)
    if match is None:
        raise ValueError('PDFium output is missing its trailer ID')
    zeroed = data[:match.start()] + b'/ID[<' + b'0' * 32 + b'><' + b'0' * 32 + b'>]' + data[match.end():]
    identifier = hashlib.sha256(zeroed).hexdigest()[:32].upper().encode()
    replacement = b'/ID[<' + identifier + b'><' + identifier + b'>]'
    return data[:match.start()] + replacement + data[match.end():]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--prepare-dataset', type=Path)
    ap.add_argument('--exclude-selection', type=Path)
    args = ap.parse_args()
    if args.prepare_dataset:
        if not args.exclude_selection:
            ap.error('--exclude-selection is required with --prepare-dataset')
        make_source_data(args.prepare_dataset, args.exclude_selection)
    records = json.loads(DATA.read_text())
    assert len(records) == len({r['doc_id'] for r in records}) == 80
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = []
    sems = set()
    for i, row in enumerate(records):
        quality = ['native', 'clean_scan', 'mixed', 'lower_scan'][i % 4]
        band = (i // 4) % 10
        kind = 'ink' if band < 4 else 'electronic' if band == 4 else 'none'
        filename = sha(('controlled-v1-' + row['doc_id']).encode())[:20] + '.pdf'
        path = args.output / filename
        boxes, sig_evidence, pages, sig_page = build_pdf(row, i, quality, kind, path)
        normalized = row['source_text'].lower()
        for name in (row['vendor'], row['client']):
            normalized = normalized.replace(name.lower(), '<party>')
        normalized = re.sub(r'\d+', '#', normalized)
        normalized = re.sub(r'\s+', ' ', normalized).strip()
        semantic = sha(normalized.encode())
        assert semantic not in sems, (row['doc_id'], semantic)
        sems.add(semantic)
        clause = role_clause(row)
        manifest.append({
            'file': filename, 'source_id': 'fictional-classifier-' + row['doc_id'], 'cohort': 'controlled',
            'family': row['kind'], 'quality': quality, 'vendor': row['vendor'] if clause else None,
            'vendor_evidence': clause or ('Mutual confidentiality terms do not identify a supplier; '
                                           'neither Party A nor Party B is a vendor by that designation.'),
            'status': 'final' if kind in ('ink', 'electronic') else 'supporting', 'signature_kind': kind,
            'signature_evidence': sig_evidence, 'signature_boxes': boxes, 'page_size_pt': [W, H],
            'sha256': sha(path.read_bytes()), 'pages': pages, 'semantic_fingerprint': semantic,
            'signature_page': sig_page, 'source_title': row['title'],
        })
    (args.output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(json.dumps({'documents': len(manifest), 'unique_sources': len({x['source_id'] for x in manifest}),
                      'unique_semantics': len(sems), 'unique_bytes': len({x['sha256'] for x in manifest})}))


if __name__ == '__main__':
    main()
