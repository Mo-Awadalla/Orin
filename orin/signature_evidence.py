"""Corroborate detector proposals with evidence in the same execution field."""
import re
from dataclasses import dataclass
from statistics import median

from PIL import Image, ImageDraw, ImageOps

from .page_layout import PageWord
from .source_sections import IllustrativeContext, illustrative_ranges, operative_text

_MARKER = re.compile(
    r"^(?:(?:by|(?:authorized |electronic )?signature|signed by)\s*:?\s*)?/+\s*s\s*/+\s*(.*)$", re.I,
)
_COMPLETION = re.compile(
    r"^(?:(?:this|the) (?:agreement|document|instrument|contract) (?:was|has been|is) )?"
    r"(?:(?:digitally|electronically) signed by|signed (?:digitally|electronically) by|"
    r"e-signed by|docusigned by)\b\s*:?\s*(.*)$", re.I,
)
_NAME_PART = re.compile(r"[^\W\d_]+(?:[.'’\-][^\W\d_]+)*\.?", re.UNICODE)
_NAME_SUFFIX = re.compile(r"(?:\s+(?:on|at|via)\b|\s+(?:date|title|by|name)\s*:|[,;|]|\s+\d{4}[-/])", re.I)
_PLACEHOLDER = re.compile(
    r"\b(?:name|here|signatory|signer|representative|undersigned|party|parties|first last|signature|"
    r"pending|unsigned|awaiting|execution|to be (?:signed|determined|completed)|on file)\b", re.I,
)
_EXAMPLE = re.compile(r"\b(?:example|sample|illustration|format|type|insert|enter)\b.*[:;]\s*$", re.I)
_ADOPTED = re.compile(
    r"^(?:the |this )?(?:electronic|digital) signature (?:was |has been |is )?adopted"
    r"(?:[.]| for (?:this|the) [\w -]+[.]?)?$", re.I,
)
_DESIGNATION = re.compile(r"(.+) (?:signatory|representative|signer)$", re.I)
_GENERIC = re.compile(r"\b(?:authorized|authorised|designated|duly|legal|official|company|party|"
                      r"supplier|customer|buyer|seller|vendor|client|contractor|your|the)\b", re.I)
_CERTIFICATE = re.compile(
    r"^(?:certificate of completion|completion certificate|electronic signing record)\s*$", re.I | re.M,
)
_COMPLETED = re.compile(r"\bstatus\s*:\s*completed\b", re.I)
_SIGNER_EVENT = re.compile(r"^(?:signer(?: name)?|recipient)\s*:\s*(.+?)[ \t]*\n"
                           r"(?:(?!\s*(?:signer|recipient)\b)[^\n]{1,150}\n){0,3}"
                           r"[ \t]*signed(?: on| at)?\s*:\s*(?=\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}(?:\b|T\d)|"
                           r"[A-Za-z]{3,9} \d{1,2},? \d{4}\b)", re.I | re.M)


def _signer_name(value):
    name = _NAME_SUFFIX.split(value, maxsplit=1)[0].strip(' .')
    parts = name.split()
    if (2 <= len(parts) <= 7 and 2 <= len(name) <= 160 and not _PLACEHOLDER.search(name)
            and all(_NAME_PART.fullmatch(p) for p in parts)
            and all(not p.islower() or p in {'de', 'del', 'da', 'dos', 'di', 'le', 'la', 'van', 'von', 'bin', 'al'}
                    for p in parts)):
        return name
    return None


def electronic_signatures(text):
    text = operative_text(text or "")
    found = []
    lines = [' '.join(line.split()) for line in text.splitlines() if line.strip()]
    for i, line in enumerate(lines):
        match = _MARKER.fullmatch(line) or _COMPLETION.fullmatch(line)
        if not match or (i and _EXAMPLE.search(lines[i-1])):
            continue
        value = match[1]
        if not value and match.re is _COMPLETION and i + 1 < len(lines):
            value = lines[i + 1]
        name = _signer_name(value)
        if not name and match.re is _MARKER and i + 1 < len(lines) and _ADOPTED.fullmatch(lines[i + 1]):
            designation = _DESIGNATION.fullmatch(value)
            if designation and _signer_name(designation[1]) and not _GENERIC.search(designation[1]):
                name = value
        if name:
            found.append(line[:match.start(1)].rstrip() + ' ' + name)
    if _CERTIFICATE.search(text) and _COMPLETED.search(text):
        for event in _SIGNER_EVENT.finditer(text):
            if name := _signer_name(event[1]):
                found.append('Completed signature: ' + name)
    return found


_FIELD = re.compile(
    r"(?:(?:(?:authorized|authorised|representative|party|officer|witness|supplier|customer|"
    r"client|contractor|employee|employer|buyer|seller|vendor|provider)(?:'s)? )*"
    r"signatures?|signed by|signed on behalf of|by:|sign here)(?:\s*[:_.\-]*\s*)$", re.I,
)
_ROLE = re.compile(
    r"(?:supplier|customer|client|contractor|employee|employer|buyer|seller|vendor|provider|licensor|licensee):?$",
    re.I,
)
_DETAILS = re.compile(r"(?:date|name|title|printed name|print name)\b", re.I)
_REPRESENTATIVE = re.compile(
    r"(?:(?:by|per)\s*:|(?:accepted by|executed by|authori[sz]ed representative|"
    r"(?:(?:signed|for and) )?on behalf of|for the party)\b\s*[:–-]?)", re.I,
)
_PRINTED_NAME = re.compile(r"[\"'‘’“”]*(?:printed name|print name|name)\b(?:\s*[:–-]|\s*$)", re.I)
_TITLE_OR_DATE = re.compile(r"\b(?:title|position|capacity|date)\b(?:\s*[:–-]|\s*$)", re.I)
_STAMP = re.compile(r"\b(?:stamp|seal)\b", re.I)
_NON_EXECUTION = re.compile(r"\b(?:admin(?:istrative)?|routing|initials?|internal use|office use|"
                            r"review(?:ed)? by|logo|stamp|seal|instructions?|checklist)\b", re.I)
_SECTION = re.compile(r"(?:(?:[\w'-]+ ){0,2}execution(?: page| block| section)?|"
                      r"(?:contract |agreement )?signatures?|executed for the parties|"
                      r"execution of (?:the|this) agreement)[:.]?", re.I)
_NON_OPERATIVE = re.compile(r"\b(?:no|not|pending|before|without|example|sample|specimen|"
                            r"awaiting|require[sd]?|proposed|deferred|draft)\b", re.I)
_DISCOVERY = re.compile(r"^(?:in witness whereof\b|(?:authorized |authorised )?signature(?:s| page)?\s*[:_]*$|"
                        r"by\s*:\s*[_\-\s]*$|(?:name|title|printed name|signed by)\s*:)", re.I | re.M)


def has_execution_fields(text):
    text = operative_text(text or "")
    return bool(_DISCOVERY.search(text)) or any(
        _SECTION.fullmatch(line.strip()) and not (_NON_EXECUTION.search(line) or _NON_OPERATIVE.search(line))
        for line in text.splitlines()
    )


def _lines(words, height, aspect):
    """Group neighbouring words, splitting parallel columns at their gutter."""
    rows = []
    for word in sorted(words, key=lambda w: (w.top + w.bottom) / 2):
        middle = (word.top + word.bottom) / 2
        if not rows or middle - rows[-1][0] > height * .65:
            rows.append((middle, []))
        rows[-1][1].append(word)
    for _, row in rows:
        part = []
        for word in sorted(row, key=lambda w: w.x0):
            if part and word.x0 - part[-1].x1 > 2 * height * aspect:
                yield part
                part = []
            part.append(word)
        yield part


def _has_strokes(image, box, explained, *, residual=False):
    """Inspect only the proposed crop, removing printed glyphs and straight form rules."""
    w, h = image.size
    left, top, right, bottom = box
    crop = image.crop(box).convert('L')
    background_rank = crop.width * crop.height * .8
    cumulative = 0
    for shade, pixels in enumerate(crop.histogram()):
        cumulative += pixels
        if cumulative >= background_rank:
            break
    cutoff = shade - 24
    if cutoff < 0:
        return False
    mask = crop.point(lambda p: 255 if p <= cutoff else 0)
    draw = ImageDraw.Draw(mask)
    for word in explained:
        draw.rectangle((int(word.x0*w)-left-1, int(word.top*h)-top-1,
                        int(word.x1*w)-left+1, int(word.bottom*h)-top+1), fill=0)
    bounds = mask.getbbox()
    if not bounds:
        return False
    mask = mask.crop(bounds)
    draw = ImageDraw.Draw(mask)
    width, height = mask.size
    rows = mask.resize((1, height), Image.Resampling.BOX).tobytes()
    cols = mask.resize((width, 1), Image.Resampling.BOX).tobytes()
    for i, density in enumerate(rows):
        if density >= 220:
            draw.line((0, i, width, i), fill=0)
    for i, density in enumerate(cols):
        if density >= 220:
            draw.line((i, 0, i, height), fill=0)
    if residual:
        return _connected_stroke(mask, max(4, .30*crop.width), max(4, .25*crop.height))
    return _connected_stroke(mask, max(4, .10*crop.width), max(4, .12*crop.height, crop.width/35))


def _connected_stroke(mask, min_width, min_height):
    """Require connected ink in both dimensions, not isolated noise or form rules."""
    if mask.width < min_width or mask.height < min_height:
        return False
    scale = min(1, 128 / max(mask.size))
    if scale < 1:
        mask = mask.resize((max(1, round(mask.width*scale)), max(1, round(mask.height*scale))),
                           Image.Resampling.BOX)
    stride = mask.width + 2
    pixels = bytearray(ImageOps.expand(mask.point(lambda p: 255 if p >= 48 else 0), 1).tobytes())
    offsets = (-stride-1, -stride, -stride+1, -1, 1, stride-1, stride, stride+1)
    for seed, value in enumerate(pixels):
        if not value:
            continue
        pixels[seed] = 0
        stack = [seed]
        top, left = divmod(seed, stride)
        bottom, right = top, left
        while stack:
            pos = stack.pop()
            y, x = divmod(pos, stride)
            left, right = min(left, x), max(right, x)
            top, bottom = min(top, y), max(bottom, y)
            if right-left >= min_width*scale and bottom-top >= min_height*scale:
                return True
            for delta in offsets:
                neighbour = pos + delta
                if pixels[neighbour]:
                    pixels[neighbour] = 0
                    stack.append(neighbour)
    return False


@dataclass(frozen=True, slots=True)
class _Row:
    words: list[PageWord]
    text: str
    left: float
    top: float
    right: float
    bottom: float

    @classmethod
    def from_words(cls, words, w, h):
        return cls(words, ' '.join(word.text for word in words), words[0].x0*w,
                   min(word.top for word in words)*h, words[-1].x1*w, max(word.bottom for word in words)*h)


@dataclass(frozen=True, slots=True)
class _SigningSlot:
    left: float
    top: float
    right: float
    baseline: float
    bottom: float

    def contains(self, box, unit):
        x, y, X, Y = box
        return (min(X, self.right) - max(x, self.left) >= .8 * (X-x)
                and min(Y, self.bottom) - max(y, self.top) >= .75 * (Y-y)
                and abs(Y-self.baseline) <= 2.2 * unit)


def _consecutive(indices):
    groups = []
    for index in sorted(indices):
        if not groups or index > groups[-1][-1] + 1:
            groups.append([index])
        else:
            groups[-1].append(index)
    return groups


class ExecutionPage:
    """Signing slots belong to the page, not to the detector that proposes ink."""

    def __init__(
        self, image, words: tuple[PageWord, ...],
        *, illustrative_context: IllustrativeContext = IllustrativeContext(),
    ):
        if 'A' in image.getbands() or 'transparency' in image.info:
            rgba = image.convert('RGBA')
            image = Image.composite(rgba.convert('L'), Image.new('L', image.size, 255), rgba.getchannel('A'))
        self.image = image
        self.words = words
        self.slots = []
        if not words:
            return
        w, h = image.size
        height = median(word.bottom - word.top for word in words)
        self.unit = height*h
        self.rows = [_Row.from_words(row, w, h) for row in _lines(words, height, h/w)]
        row_text = '\n'.join(row.text for row in self.rows)
        offsets = []
        offset = 0
        for row in self.rows:
            offsets.append((offset, offset + len(row.text)))
            offset += len(row.text) + 1
        ranges = illustrative_ranges(row_text, illustrative_context)
        self.illustrative_rows = {
            i for i, (start, end) in enumerate(offsets)
            if any(start < stop and end > begin for begin, stop in ranges)
        }
        self.illustrative_bands = tuple(
            (self.rows[min(indices)].top, self.rows[max(indices)].bottom)
            for indices in _consecutive(self.illustrative_rows)
        )
        self.slots = list(self._signing_slots())

    def _rule(self, left, start, stop):
        """Nearest aligned horizontal run, searched from its printed anchor."""
        w, h = self.image.size
        u = self.unit
        x0 = max(0, int(left - 2*u))
        y0, y1 = max(0, int(min(start, stop))), min(h, round(max(start, stop)))
        if y1 <= y0:
            return None
        band = self.image.crop((x0, y0, w, y1)).convert('L').point(lambda p: 255 if p < 205 else 0)
        data = band.tobytes()
        run = re.compile(b'\xff{%d,}' % max(4, round(5*u)))
        rows = range(band.height) if start <= stop else reversed(range(band.height))
        for y in rows:
            offset = y * band.width
            match = run.search(data, offset, offset + band.width)
            if match and abs(x0 + match.start() - offset - left) <= 2*u:
                return x0 + match.start() - offset, y0 + y, x0 + match.end() - offset
        return None

    def _slot(self, left, top, right, baseline, bottom, owner):
        u = self.unit
        for row in self.rows:
            if row is owner or row.bottom <= top or row.top >= bottom:
                continue
            # Printed captions and neighbouring columns bound the writing space.
            if row.left > left + 2*u and (
                _NON_EXECUTION.search(row.text) or _FIELD.fullmatch(row.text)
                or _ROLE.fullmatch(row.text) or _REPRESENTATIVE.match(row.text)
                or (len(row.words) >= 2 and all(w.confidence is None for w in row.words))
            ):
                right = min(right, row.left)
            elif row.left <= left + 2*u and row.right >= left and _NON_EXECUTION.search(row.text):
                return
        if right - left >= 3*u and top < bottom:
            yield _SigningSlot(left, top, right, baseline, bottom)

    def _signing_slots(self):
        width, _ = self.image.size
        u = self.unit
        for row_index, row in enumerate(self.rows):
            if (row_index in self.illustrative_rows
                    or _NON_EXECUTION.search(row.text) or _NON_OPERATIVE.search(row.text)):
                continue
            edge = row.right if _FIELD.fullmatch(row.text) else None
            if edge is None:
                # OCR can put a guess for the pen strokes on the caption's line.
                for i, word in enumerate(row.words[:-1]):
                    if (word.text.endswith(':') and _FIELD.fullmatch(' '.join(w.text for w in row.words[:i+1]))
                            and row.words[i+1].confidence is not None):
                        edge = word.x1 * width
                        break
            if edge is not None:
                yield from self._slot(edge - .4*u, row.top - 2*u, min(width, edge + 18*u),
                                      row.bottom, row.bottom + 1.7*u, row)
                if _FIELD.fullmatch(row.text):
                    yield from self._slot(row.left - .6*u, row.top - 6*u,
                                          min(width, row.left + 18*u), row.top, row.bottom, row)
            rep = _REPRESENTATIVE.match(row.text)
            if rep:
                details = [other.text for other in self.rows if row.top < other.top <= row.bottom + 4*u
                           and abs(other.left - row.left) <= 2*u]
                if any(_PRINTED_NAME.match(detail) for detail in details):
                    rule = self._rule(row.left, row.top, row.top - 5*u)
                    if rule:
                        left, base, right = rule
                    elif row.text[rep.end():].strip() and any(
                        _TITLE_OR_DATE.search(other.text) for other in self.rows
                        if row.top < other.top <= row.bottom + 4*u and row.left-2*u <= other.left <= row.left+18*u
                    ):
                        left, base, right = row.left, row.top - u, min(width, row.left + 20*u)
                    else:
                        continue
                    yield from self._slot(left - .5*u, base - 6*u, right + .5*u, base, base + u, row)
            if edge is None and not _SECTION.fullmatch(row.text):
                continue
            rule = self._rule(row.left, row.bottom, row.bottom + 14*u)
            if not rule:
                continue
            left, base, right = rule
            # A rule used by a routing or review row is not a signature baseline.
            aligned = [other for other in self.rows if row.bottom <= other.top <= base + 2*u
                       and other.left - 2*u <= left <= other.right]
            if any(_NON_EXECUTION.search(other.text) for other in aligned):
                continue
            top = max([row.bottom, base - 6*u] +
                      [line.bottom for line in aligned if line.bottom < base and line.words[0].confidence is None])
            yield from self._slot(left-.5*u, top, right, base, base + u, row)

    def assess(self, bbox):
        w, h = self.image.size
        left, top, right, bottom = (round(n) for n in bbox)
        box = max(0, left), max(0, top), min(w, right), min(h, bottom)
        if box[0] >= box[2] or box[1] >= box[3]:
            return 'unresolved', 'invalid_box'
        if not self.words:
            return 'unresolved', 'no_word_layout'
        if any(top <= (box[1] + box[3]) / 2 <= bottom for top, bottom in self.illustrative_bands):
            return 'rejected', 'illustrative_source'
        x, y, X, Y = box[0]/w, box[1]/h, box[2]/w, box[3]/h
        explained, entries = [], []
        for row in self.rows:
            if row.right < box[0] or row.left > box[2] or row.bottom < box[1] or row.top > box[3]:
                continue
            overlap = [word for word in row.words if word.x0 < X and word.x1 > x and word.top < Y and word.bottom > y]
            if any(_STAMP.search(word.text) for word in overlap):
                return 'rejected', 'stamp_text'
            outside = ' '.join(word.text for word in row.words if word not in overlap)
            printed = (_FIELD.fullmatch(row.text) or _DETAILS.match(row.text) or
                       (outside and len(row.words) >= 4 and not _FIELD.fullmatch(outside)))
            for word in overlap:
                if printed or word.confidence is None:
                    explained.append(word)
                elif x <= (word.x0+word.x1)/2 <= X and y <= (word.top+word.bottom)/2 <= Y:
                    entries.append(word)
        if not _has_strokes(self.image, box, explained):
            return 'rejected', 'printed_text_or_empty_field'
        crops = []
        for slot in self.slots:
            if slot.contains(box, self.unit):
                crops.append((max(box[0], round(slot.left)), max(box[1], round(slot.top)),
                              min(box[2], round(slot.right)), min(box[3], round(slot.bottom))))
        if not crops:
            # RF-DETR can return one box for multiple independently occupied fields.
            occupied = []
            for slot in self.slots:
                section = (max(box[0], round(slot.left)), max(box[1], round(slot.top)),
                           min(box[2], round(slot.right)), min(box[3], round(slot.bottom)))
                if (section[2] - section[0] >= .30 * (box[2] - box[0])
                        and section[3] - section[1] >= .75 * (box[3] - box[1])
                        and slot.contains(section, self.unit)
                        and _has_strokes(self.image, section, explained, residual=True)):
                    occupied.append((slot, section))
            for first, left in occupied:
                for second, right in occupied:
                    if (abs(first.baseline - second.baseline) <= self.unit
                            and right[0] >= left[2] - self.unit
                            and right[2] - left[0] >= .8 * (box[2] - box[0])):
                        crops.extend((left, right))
        if not crops:
            return 'unresolved', 'no_execution_field'
        if not any(crop == box or _has_strokes(self.image, crop, explained) for crop in crops):
            return 'unresolved', 'ink_outside_execution_field'
        entries = [word for word in entries if any(c.isalnum() for c in word.text)]
        if entries:
            heights = [word.bottom-word.top for word in self.words if word not in entries]
            normal = median(heights) if heights else self.unit/h
            if (all(.65*normal <= word.bottom-word.top <= 1.4*normal or word.text.isupper() for word in entries)
                    and not any(_has_strokes(self.image, crop, explained + entries, residual=True) for crop in crops)):
                return 'unresolved', 'possible_printed_entry'
        return 'confirmed', 'ink_at_execution_field'
