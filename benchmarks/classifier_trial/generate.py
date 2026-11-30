"""Generate the fictional, split-disjoint document corpus for the classifier trial.

Output layout under --out:
  files/<16 hex>.pdf     inputs; names carry no label, split or condition
  documents.jsonl        one row per logical document with its label and template keys
  files.jsonl            one row per file: doc_id, condition, sha256
  leakage_check.json     split-disjointness evidence; generation fails if any check fails
"""

import argparse
import hashlib
import io
import json
import random
import re
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

import language as L
import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

FIXED_DATE = time.gmtime(1767225600)  # 2026-01-01T00:00:00Z, keeps scan PDFs byte-reproducible
DUE_MONTHS = ["March", "June", "September", "December"]
SIGNED_MONTHS = ["January", "April", "July", "October"]
SPLITS = ("fit", "val", "test")
CONDITIONS = ("digital", "scan_clean", "scan_l1", "scan_l2", "scan_l3")
DOCS_PER_CLASS = {"fit": 50, "val": 15, "test": 24}
OOD_DOCS = {"fit": 0, "val": 24, "test": 30}
STYLES_PER_SPLIT = {"fit": 12, "val": 5, "test": 7}
VENDORS_PER_SPLIT = {"fit": 24, "val": 8, "test": 12}
# Pool partitions as (fit, val, test) counts.
PARTS = {
    "titles": (3, 2, 2),
    "intros": (1, 1, 1),
    "clauses": (4, 3, 3),
    "references": (2, 2, 2),
    "generic": (5, 5, 5),
    "ood_kinds": (0, 3, 4),
    "vendor_roots": (24, 8, 8),
    "client_roots": (10, 4, 4),
}
FONTS = [("Helvetica", "Helvetica-Bold"), ("Times-Roman", "Times-Bold"), ("Courier", "Courier-Bold")]
SCAN = {
    "scan_clean": dict(
        dpi=200,
        rot=0.4,
        blur=0.0,
        noise=3,
        contrast=1.0,
        shadow=0.0,
        speckle=0.0,
        fade=0.0,
        stamp=0.0,
        down=1.0,
        jpeg=90,
    ),
    "scan_l1": dict(
        dpi=150,
        rot=1.2,
        blur=0.5,
        noise=8,
        contrast=0.9,
        shadow=0.06,
        speckle=0.0005,
        fade=0.03,
        stamp=0.2,
        down=1.0,
        jpeg=75,
    ),
    "scan_l2": dict(
        dpi=150,
        rot=2.5,
        blur=0.9,
        noise=14,
        contrast=0.8,
        shadow=0.12,
        speckle=0.002,
        fade=0.12,
        stamp=0.6,
        down=0.8,
        jpeg=55,
    ),
    "scan_l3": dict(
        dpi=150,
        rot=4.0,
        blur=1.2,
        noise=20,
        contrast=0.7,
        shadow=0.2,
        speckle=0.004,
        fade=0.25,
        stamp=0.9,
        down=0.6,
        jpeg=40,
    ),
}
TYPE_PHRASES = {
    "MSA": r"master (?:services |professional services |subscription and services )?agreement|master agreement",
    "SOW": r"statement of work|work order|scope of work|task order",
    "NDA": r"non-?disclosure|confidentiality agreement|confidential disclosure",
    "PO": r"purchase order",
    "AMD": r"amendment|addendum|amending",
    "LICENSE": r"licen[cs]e agreement|end user license",
}


@dataclass(frozen=True)
class HouseStyle:
    id: str
    font: str
    bold: str
    size: float
    leading: float
    margin: float
    title_align: str
    title_size: float
    title_upper: bool
    letterhead: str
    numbering: str
    heading_inline: bool
    footer: str
    form_code: str
    parties: str
    meta_right: bool


def partition(pool, counts, rng):
    order = list(range(len(pool)))
    rng.shuffle(order)
    out, start = {}, 0
    for split, n in zip(SPLITS, counts):
        out[split] = sorted(order[start : start + n])
        start += n
    return out


def make_style(sid, rng):
    font, bold = rng.choice(FONTS)
    size = rng.uniform(9.0, 11.5) if font != "Courier" else rng.uniform(8.5, 10.0)
    return HouseStyle(
        id=sid,
        font=font,
        bold=bold,
        size=round(size, 1),
        leading=round(rng.uniform(1.15, 1.45), 2),
        margin=rng.choice([54, 63, 72, 81, 90]),
        title_align=rng.choice(["center", "left"]),
        title_size=rng.choice([13, 14, 16, 18, 20]),
        title_upper=rng.random() < 0.5,
        letterhead=rng.choice(["none", "bar", "logo", "rules"]),
        numbering=rng.choice(["dot", "section", "article", "decimal"]),
        heading_inline=rng.random() < 0.5,
        footer=rng.choice(["page", "confidential", "form"]),
        form_code=f"F-{rng.randint(100, 999)}-{rng.choice('ABCDEFGH')}",
        parties=rng.choice(["para", "columns"]),
        meta_right=rng.random() < 0.5,
    )


def plan(seed):
    rng = random.Random(seed)
    parts = {
        "vendor_roots": partition(L.VENDOR_ROOTS, PARTS["vendor_roots"], rng),
        "client_roots": partition(L.CLIENT_ROOTS, PARTS["client_roots"], rng),
        "generic": partition(L.GENERIC, PARTS["generic"], rng),
        "ood_kinds": partition(sorted(L.OOD), PARTS["ood_kinds"], rng),
    }
    for c in L.CLASSES:
        parts[f"titles/{c}"] = partition(L.TITLES[c], PARTS["titles"], rng)
        parts[f"intros/{c}"] = partition(L.INTROS[c], PARTS["intros"], rng)
        parts[f"clauses/{c}"] = partition(L.CLAUSES[c], PARTS["clauses"], rng)
        parts[f"references/{c}"] = partition(L.REFERENCES[c], PARTS["references"], rng)
        parts[f"roles/{c}"] = partition(L.ROLES[c], (1, 1, 1), rng)
    for t, spec in L.TABLES.items():
        parts[f"table_headers/{t}"] = partition(spec["headers"], (1, 1, 1), rng)
        parts[f"table_items/{t}"] = partition(spec["items"], (len(spec["items"]) // 3,) * 3, rng)

    styles, vendors, clients = {}, {}, {}
    n = 0
    for split in SPLITS:
        styles[split] = []
        for _ in range(STYLES_PER_SPLIT[split]):
            styles[split].append(make_style(f"S{n:02d}", rng))
            n += 1
        roots = [L.VENDOR_ROOTS[i] for i in parts["vendor_roots"][split]]
        vendors[split] = []
        for i in range(VENDORS_PER_SPLIT[split]):
            suffix = L.VENDOR_SUFFIXES[(i * 3 + len(split)) % len(L.VENDOR_SUFFIXES)]
            name = f"{roots[i % len(roots)]} {suffix} {rng.choice(L.ENTITY)}"
            vendors[split].append((name, rng.choice(styles[split]).id))
        croots = [L.CLIENT_ROOTS[i] for i in parts["client_roots"][split]]
        clients[split] = [f"{r} {rng.choice(L.CLIENT_SUFFIXES)}" for r in croots]
    style_by_id = {s.id: s for ss in styles.values() for s in ss}

    docs = []
    for split in SPLITS:
        kinds = [(c, False) for c in L.CLASSES for _ in range(DOCS_PER_CLASS[split])]
        ood = [sorted(L.OOD)[i] for i in parts["ood_kinds"][split]]
        kinds += [(ood[i % len(ood)], True) for i in range(OOD_DOCS[split])] if ood else []
        for kind, is_ood in kinds:
            docs.append(make_doc(rng, split, kind, is_ood, parts, vendors[split], clients[split]))
    return docs, style_by_id, parts


def values(rng, vendor, client):
    return dict(
        vendor=vendor,
        client=client,
        project=rng.choice(L.PROJECTS),
        n=rng.randint(1, 14),
        k=rng.randint(1, 4),
        po=f"45{rng.randint(0, 999999):06d}",
        date=f"{rng.choice(DUE_MONTHS)} {rng.randint(1, 28)}, {rng.randint(2024, 2027)}",
        date2=f"{rng.choice(SIGNED_MONTHS)} {rng.randint(1, 28)}, {rng.randint(2019, 2024)}",
        years=rng.randint(2, 5),
        net=rng.choice([30, 45, 60]),
        amount=f"${rng.randint(5, 900) * 1000:,}",
        phases=rng.randint(2, 4),
        weeks=rng.randint(6, 26),
        headcount=rng.randint(2, 6),
        basis=rng.choice(["time and materials", "fixed fee"]),
        trips=rng.randint(2, 4),
        dock=rng.choice("ABCDE"),
        city=rng.choice(L.CITIES),
        cert=f"EX-{rng.randint(10000, 99999)}",
        person=rng.choice(L.PEOPLE),
        sec=f"{rng.randint(2, 14)}.{rng.randint(1, 6)}",
        exhibit=rng.choice("ABCD"),
        pct=rng.randint(3, 8),
        seats=rng.choice([25, 50, 100, 250, 500]),
        state=rng.choice(L.STATES),
        base="",
    )


def make_doc(rng, split, kind, is_ood, parts, vendors, clients):
    vendor, style_id = rng.choice(vendors)
    v = values(rng, vendor, rng.choice(clients))
    keys = {}
    if is_ood:
        spec = L.OOD[kind]
        title_i = rng.randrange(len(spec["titles"]))
        title, intro = spec["titles"][title_i], spec["intro"]
        clauses = [("ood", kind, i) for i in range(len(spec["clauses"]))]
        refs, has_table = [], rng.random() < spec["table"]
        roles = None if kind in ("cover_letter", "meeting_minutes", "privacy_notice") else ("Issuer", "Recipient")
        keys["title"] = f"ood/{kind}/{title_i}"
    else:
        if kind == "AMD":
            base = rng.choice(sorted(L.AMENDABLE))
            v["base"] = L.AMENDABLE[base].format(n=v["n"])
            keys["amended_type"] = base
        title_i = rng.choice(parts[f"titles/{kind}"][split])
        intro_i = parts[f"intros/{kind}"][split][0]
        role_i = parts[f"roles/{kind}"][split][0]
        title, intro, roles = L.TITLES[kind][title_i], L.INTROS[kind][intro_i], L.ROLES[kind][role_i]
        pool = parts[f"clauses/{kind}"][split]
        clauses = [("class", kind, i) for i in rng.sample(pool, k=min(len(pool), rng.randint(3, 4)))]
        rpool = parts[f"references/{kind}"][split]
        refs = rng.sample(rpool, k=rng.choice([0, 1, 1, 2]))
        has_table = rng.random() < L.TABLE_RATES[kind]
        keys.update(title=f"{kind}/{title_i}", intro=f"{kind}/{intro_i}", roles=f"{kind}/{role_i}")
    table = None
    if has_table:
        table, keys["table"] = build_table(kind, split, parts, v, rng)
    generic = rng.sample(parts["generic"][split], k=rng.randint(3, 5))
    clauses += [("generic", None, i) for i in generic]
    keys.update(
        clauses=[f"{k}/{c}/{i}" for k, c, i in clauses],
        references=[f"{kind}/{i}" for i in refs],
    )
    return dict(
        doc_id=f"{rng.getrandbits(48):012x}",
        split=split,
        label="ABSTAIN" if is_ood else kind,
        kind=kind,
        vendor=vendor,
        client=v["client"],
        style=style_id,
        title=title.format(**v),
        intro=intro.format(**v),
        roles=roles,
        clauses=clauses,
        references=[L.REFERENCES[kind][i].format(**v) for i in refs],
        table=table,
        values=v,
        keys=keys,
        seed=rng.getrandbits(32),
    )


def clause_text(c, v):
    origin, kind, i = c
    if origin == "class":
        head, body = L.CLAUSES[kind][i]
    elif origin == "generic":
        head, body = L.GENERIC[i]
    else:
        head, body = L.OOD[kind]["clauses"][i]
    return head.format(**v), body.format(**v)


def build_table(kind, split, parts, v, rng):
    """Return ((header, rows), key). Invoices borrow the split's purchase order vocabulary as a hard negative."""
    if kind == "vendor_form":
        return (
            ["Field", "Value"],
            [
                ["Legal name", v["vendor"]],
                ["City", v["city"]],
                ["Contact", v["person"]],
                ["Payment terms", f"Net {v['net']}"],
            ],
        ), "ood/vendor_form"
    if kind == "insurance_certificate":
        return (
            ["Coverage", "Limit"],
            [["General liability", v["amount"]], ["Auto liability", "$1,000,000"], ["Umbrella", "$5,000,000"]],
        ), "ood/insurance"
    t = "PO" if kind == "invoice" else kind
    spec = L.TABLES[t]
    header_i = parts[f"table_headers/{t}"][split][0]
    item_ids = rng.sample(parts[f"table_items/{t}"][split], k=rng.randint(2, 4))
    names = [spec["items"][i] for i in item_ids]

    def money(lo, hi):
        return f"${rng.randint(lo, hi) * 100:,}"

    if t == "PO":
        rows = []
        for n in names:
            q, p = rng.randint(1, 40), rng.randint(20, 4000)
            rows.append([n, str(q), f"${p:,}.00", f"${q * p:,}.00"])
    elif t == "SOW":
        rows = [[n, v["date"], money(100, 900)] for n in names]
    elif t == "LICENSE":
        rows = [[n, str(v["seats"]), money(50, 2000)] for n in names]
    elif t == "MSA":
        rows = [[n, f"${rng.randint(90, 320)}"] for n in names]
    else:
        rows = []
        for n in names:
            a = rng.randint(50, 900) * 100
            rows.append([n, f"${a:,}", f"${int(a * (1 + v['pct'] / 100)):,}"])
    return (spec["headers"][header_i], rows), f"{t}/h{header_i}/" + ",".join(map(str, sorted(item_ids)))


class Writer:
    def __init__(self, out, style, vendor):
        self.c = canvas.Canvas(out, pagesize=letter, invariant=1)
        self.s, self.vendor, self.page = style, vendor, 0
        self.w, self.h = letter
        self.sentences = []
        self.new_page()

    def new_page(self):
        if self.page:
            self.footer()
            self.c.showPage()
        self.page += 1
        s, c = self.s, self.c
        top = self.h - 40
        if self.page == 1 and s.letterhead == "bar":
            c.setFillGray(0.25)
            c.rect(0, self.h - 70, self.w, 70, fill=1, stroke=0)
            c.setFillGray(1)
            c.setFont(s.bold, 16)
            c.drawString(s.margin, self.h - 45, self.vendor)
            c.setFillGray(0)
            top = self.h - 95
        elif self.page == 1 and s.letterhead == "logo":
            c.setFillGray(0.4)
            c.circle(s.margin + 14, self.h - 50, 14, fill=1, stroke=0)
            c.setFillGray(0)
            c.setFont(s.bold, 14)
            c.drawString(s.margin + 36, self.h - 55, self.vendor)
            c.line(s.margin, self.h - 72, self.w - s.margin, self.h - 72)
            top = self.h - 95
        elif self.page == 1 and s.letterhead == "rules":
            c.setFont(s.bold, 12)
            c.drawCentredString(self.w / 2, self.h - 45, self.vendor.upper())
            c.line(s.margin, self.h - 55, self.w - s.margin, self.h - 55)
            c.line(s.margin, self.h - 58, self.w - s.margin, self.h - 58)
            top = self.h - 85
        else:
            c.setFont(s.font, 8)
            c.drawRightString(self.w - s.margin, self.h - 36, self.vendor)
            top = self.h - 60
        self.y = top

    def footer(self):
        s, c = self.s, self.c
        c.setFont(s.font, 7.5)
        text = {
            "page": f"Page {self.page}",
            "confidential": f"{self.vendor} | Confidential | Page {self.page}",
            "form": f"{s.form_code}   Page {self.page}",
        }[s.footer]
        c.drawCentredString(self.w / 2, 30, text)

    def need(self, h):
        if self.y - h < 60:
            self.new_page()

    def lines(self, text, font, size, width=None, x=None, align="left"):
        s = self.s
        width = width or self.w - 2 * s.margin
        x = s.margin if x is None else x
        lead = size * s.leading
        self.sentences.append(text)
        for line in simpleSplit(text, font, size, width):
            self.need(lead)
            self.c.setFont(font, size)
            if align == "center":
                self.c.drawCentredString(self.w / 2, self.y - size, line)
            else:
                self.c.drawString(x, self.y - size, line)
            self.y -= lead

    def gap(self, h):
        self.y -= h

    def title(self, text):
        s = self.s
        self.lines(text.upper() if s.title_upper else text, s.bold, s.title_size, align=s.title_align)
        self.gap(8)

    def meta(self, rows):
        s = self.s
        for r in rows:
            self.need(s.size * 1.4)
            self.c.setFont(s.font, s.size - 1)
            if s.meta_right:
                self.c.drawRightString(self.w - s.margin, self.y - s.size, r)
            else:
                self.c.drawString(s.margin, self.y - s.size, r)
            self.sentences.append(r)
            self.y -= s.size * 1.4
        self.gap(6)

    def parties(self, vendor, client, role_v, role_c):
        s = self.s
        if s.parties == "columns":
            self.need(s.size * 5)
            half = (self.w - 2 * s.margin) / 2
            for i, (name, role) in enumerate([(vendor, role_v), (client, role_c)]):
                self.c.setFont(s.bold, s.size)
                self.c.drawString(s.margin + i * half, self.y - s.size, role)
                self.c.setFont(s.font, s.size)
                self.c.drawString(s.margin + i * half, self.y - 2.4 * s.size, name)
            self.sentences += [role_v, vendor, role_c, client]
            self.y -= s.size * 4
        else:
            self.lines(f'Between {vendor} (the "{role_v}") and {client} (the "{role_c}").', s.font, s.size)
            self.gap(4)

    def clause(self, number, head, body):
        s = self.s
        label = {
            "dot": f"{number}. {head}",
            "section": f"Section {number}. {head}",
            "article": f"Article {number}: {head}",
            "decimal": f"{number}.0 {head}",
        }[s.numbering]
        if s.heading_inline:
            self.lines(f"{label}. {body}", s.font, s.size)
        else:
            self.need(s.size * 3)
            self.lines(label, s.bold, s.size)
            self.lines(body, s.font, s.size)
        self.gap(s.size * 0.6)

    def table(self, header, rows):
        s = self.s
        width = self.w - 2 * s.margin
        col = width / len(header)
        rh = s.size * 1.8
        self.need(rh * (len(rows) + 1) + 6)
        for r, row in enumerate([header] + rows):
            self.c.setFont(s.bold if r == 0 else s.font, s.size - 0.5)
            for i, cell in enumerate(row):
                self.c.drawString(s.margin + i * col + 3, self.y - s.size * 1.25, cell)
            self.c.rect(s.margin, self.y - rh, width, rh, fill=0, stroke=1)
            self.sentences.append(" | ".join(row))
            self.y -= rh
        self.gap(10)

    def signatures(self, names):
        s = self.s
        self.need(s.size * 9)
        half = (self.w - 2 * s.margin) / 2
        self.gap(10)
        for i, n in enumerate(names):
            x = s.margin + i * half
            self.c.setFont(s.bold, s.size)
            self.c.drawString(x, self.y - s.size, n)
            self.c.setFont(s.font, s.size)
            for j, f in enumerate(["By: ______________________", "Name:", "Title:", "Date:"]):
                self.c.drawString(x, self.y - (2.6 + j * 1.6) * s.size, f)
        self.y -= s.size * 9

    def save(self):
        self.footer()
        self.c.save()


def render_digital(doc, style, path):
    rng = random.Random(doc["seed"])
    v = doc["values"]
    w = Writer(str(path), style, doc["vendor"])
    w.title(doc["title"])
    w.meta(
        [
            f"Reference {rng.choice(['REF', 'DOC', 'ID'])}-{rng.randint(1000, 9999)}-{rng.choice('KLMNPQ')}",
            f"Dated {v['date']}",
        ]
    )
    kind = doc["kind"]
    if doc["roles"]:
        w.parties(doc["vendor"], doc["client"], *doc["roles"])
    w.lines(doc["intro"], style.font, style.size)
    w.gap(6)
    body = list(doc["clauses"])
    rng.shuffle(body)
    refs = list(doc["references"])
    table_at = rng.randint(0, 2) if doc["table"] else -1
    if kind == "PO" and doc["table"]:
        table_at = 0
    for i, c in enumerate(body):
        if i == table_at:
            w.table(*doc["table"])
        head, text = clause_text(c, v)
        if refs and rng.random() < 0.5:
            text = f"{text} {refs.pop()}"
        w.clause(i + 1, head, text)
    for r in refs:
        w.lines(r, style.font, style.size)
        w.gap(4)
    if kind in L.CLASSES or kind == "board_resolution":
        w.signatures([doc["vendor"], doc["client"]] if kind != "board_resolution" else ["Director", "Secretary"])
    w.save()
    return w.sentences


def degrade(img, p, rng, nprng, page_no):
    s = rng.uniform(-p["rot"], p["rot"])
    img = img.rotate(s, resample=Image.BICUBIC, expand=False, fillcolor=235)
    if p["down"] < 1:
        size = img.size
        img = img.resize((int(size[0] * p["down"]), int(size[1] * p["down"])), Image.BILINEAR).resize(
            size, Image.BILINEAR
        )
    if p["stamp"] and page_no == 0 and rng.random() < p["stamp"]:
        stamp = Image.new("L", (360, 110), 255)
        d = ImageDraw.Draw(stamp)
        d.rectangle([4, 4, 355, 105], outline=90, width=6)
        d.text((22, 24), rng.choice(L.STAMPS), fill=90, font=ImageFont.load_default(size=52))
        stamp = stamp.rotate(rng.uniform(-25, 25), expand=True, fillcolor=255)
        x = rng.randint(0, img.width - stamp.width)
        y = rng.randint(0, img.height // 2)
        region = img.crop((x, y, x + stamp.width, y + stamp.height))
        img.paste(Image.fromarray(np.minimum(np.asarray(region), np.asarray(stamp))), (x, y))
    if p["blur"]:
        img = img.filter(ImageFilter.GaussianBlur(p["blur"]))
    a = np.asarray(img).astype(np.float32)
    if p["fade"]:
        dark = (a < 140) & (nprng.random(a.shape) < p["fade"])
        a[dark] = nprng.uniform(150, 225, dark.sum())
    a = (a - 128) * p["contrast"] + 128 + (1 - p["contrast"]) * 40
    if p["shadow"]:
        ramp = np.linspace(1 - p["shadow"], 1, a.shape[1])[None, :]
        a *= ramp if rng.random() < 0.5 else ramp[:, ::-1]
    a += nprng.normal(0, p["noise"], a.shape)
    if p["speckle"]:
        a[nprng.random(a.shape) < p["speckle"]] = 0
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), "L")


def render_scan(src, dst, condition, seed):
    p = SCAN[condition]
    rng = random.Random(seed)
    nprng = np.random.default_rng(seed)
    pdf = pdfium.PdfDocument(str(src))
    pages = []
    for i in range(len(pdf)):
        img = pdf[i].render(scale=p["dpi"] / 72, grayscale=True).to_pil().convert("L")
        pages.append(degrade(img, p, rng, nprng, i))
    pdf.close()
    buf = io.BytesIO()
    pages[0].save(
        buf,
        "PDF",
        save_all=True,
        append_images=pages[1:],
        resolution=p["dpi"],
        quality=p["jpeg"],
        creationDate=FIXED_DATE,
        modDate=FIXED_DATE,
    )
    Path(dst).write_bytes(buf.getvalue())


def scan_job(args):
    render_scan(*args)
    return args[1]


def leakage_report(docs, file_rows, sentences):
    split_sets = defaultdict(lambda: defaultdict(set))
    for d in docs:
        sp = split_sets[d["split"]]
        sp["vendor"].add(d["vendor"])
        sp["vendor_root"].add(d["vendor"].split(" ")[0])
        sp["client"].add(d["client"])
        sp["style"].add(d["style"])
        sp["doc_id"].add(d["doc_id"])
        for k in ("title", "intro", "roles"):
            if k in d["keys"]:
                sp[k].add(d["keys"][k])
        if d["keys"].get("table", "ood/").split("/")[0] != "ood":
            t, header, items = d["keys"]["table"].split("/")
            sp["table_header"].add(f"{t}/{header}")
            sp["table_item"].update(f"{t}/{i}" for i in items.split(","))
        sp["clause"].update(d["keys"]["clauses"])
        sp["reference"].update(d["keys"]["references"])
        if d["label"] == "ABSTAIN":
            sp["ood_kind"].add(d["kind"])
    overlaps = {}
    for key in sorted({k for s in split_sets.values() for k in s}):
        for a, b in [("fit", "val"), ("fit", "test"), ("val", "test")]:
            shared = split_sets[a][key] & split_sets[b][key]
            overlaps[f"{key}:{a}/{b}"] = sorted(shared)
    names_ok = all(re.fullmatch(r"[0-9a-f]{16}\.pdf", r["file"]) for r in file_rows)
    doc_split = {d["doc_id"]: d["split"] for d in docs}
    file_split_ok = all(r["doc_id"] in doc_split for r in file_rows)

    names = sorted({d["vendor"].lower() for d in docs} | {d["client"].lower() for d in docs}, key=len, reverse=True)
    name_rx = re.compile("|".join(re.escape(n) for n in names))

    def norm(t):
        return re.sub(r"\d[\d,./$-]*", "#", name_rx.sub("<name>", t.lower())).strip()

    by_split = defaultdict(lambda: defaultdict(set))
    for d in docs:
        for t in sentences[d["doc_id"]]:
            by_split[d["split"]][norm(t)].add(d["kind"])
    shared_text = {}
    for a, b in [("fit", "test"), ("fit", "val")]:
        common = set(by_split[a]) & set(by_split[b])
        shared_text[f"{a}/{b}"] = sorted(
            [{"text": t, "fit_kinds": sorted(by_split[a][t]), "other_kinds": sorted(by_split[b][t])} for t in common],
            key=lambda r: r["text"],
        )
    # A line seen in exactly one fit class that reappears in the same class elsewhere is a template leak.
    same_class = [
        r
        for rows in shared_text.values()
        for r in rows
        if len(r["fit_kinds"]) == 1 and r["fit_kinds"][0] in r["other_kinds"]
    ]
    report = {
        "template_and_name_overlaps": {k: v for k, v in overlaps.items() if v},
        "filenames_are_opaque_hex": names_ok,
        "every_file_maps_to_one_document": file_split_ok,
        "shared_normalised_lines": shared_text,
        "shared_lines_tied_to_one_class_in_both_splits": same_class,
    }
    report["passed"] = not report["template_and_name_overlaps"] and not same_class and names_ok and file_split_ok
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--seed", type=int, default=20261130)
    ap.add_argument("--workers", type=int, default=2, help="scan rendering processes; keep low on a shared host")
    args = ap.parse_args()
    files_dir = args.out / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    tmp = args.out / "digital_src"
    tmp.mkdir(exist_ok=True)

    docs, styles, _ = plan(args.seed)
    rng = random.Random(args.seed + 1)
    sentences, file_rows, scan_jobs = {}, [], []
    for d in docs:
        src = tmp / f"{d['doc_id']}.pdf"
        sentences[d["doc_id"]] = render_digital(d, styles[d["style"]], src)
        if d["split"] == "test":
            conds = list(CONDITIONS)
        elif d["split"] == "val":
            conds = [rng.choice(CONDITIONS)]
        else:
            conds = ["digital", rng.choice(["scan_clean", "scan_l1", "scan_l2"])]
        for cond in conds:
            name = f"{rng.getrandbits(64):016x}.pdf"
            file_rows.append({"file": name, "doc_id": d["doc_id"], "condition": cond})
            if cond == "digital":
                (files_dir / name).write_bytes(src.read_bytes())
            else:
                scan_jobs.append((src, files_dir / name, cond, rng.getrandbits(32)))
    with ProcessPoolExecutor(args.workers) as ex:
        list(ex.map(scan_job, scan_jobs, chunksize=8))
    for r in file_rows:
        r["sha256"] = hashlib.sha256((files_dir / r["file"]).read_bytes()).hexdigest()

    text_by_doc = {d["doc_id"]: " ".join(sentences[d["doc_id"]]).lower() for d in docs}
    with open(args.out / "documents.jsonl", "w") as f:
        for d in docs:
            row = {k: d[k] for k in ("doc_id", "split", "label", "kind", "vendor", "client", "style", "title", "keys")}
            row["has_table"] = d["table"] is not None
            row["names_other_types"] = sorted(
                c for c, rx in TYPE_PHRASES.items() if c != d["label"] and re.search(rx, text_by_doc[d["doc_id"]])
            )
            row["reference_sentences"] = d["references"]
            f.write(json.dumps(row) + "\n")
    with open(args.out / "styles.json", "w") as f:
        json.dump({k: asdict(v) for k, v in styles.items()}, f, indent=1)
    report = leakage_report(docs, file_rows, sentences)
    (args.out / "leakage_check.json").write_text(json.dumps(report, indent=1))
    counts = defaultdict(int)
    for d in docs:
        counts[(d["split"], d["label"])] += 1
    print(
        json.dumps(
            {
                "documents": len(docs),
                "files": len(file_rows),
                "per_split_label": {f"{s}/{label}": n for (s, label), n in sorted(counts.items())},
                "leakage_passed": report["passed"],
            },
            indent=1,
        )
    )
    if not report["passed"]:
        raise SystemExit("leakage check failed; see leakage_check.json")
    manifest = args.out / "files.jsonl"
    temporary = manifest.with_suffix(".tmp")
    with temporary.open("w") as f:
        for row in file_rows:
            f.write(json.dumps(row) + "\n")
    temporary.replace(manifest)


if __name__ == "__main__":
    main()
