"""Ground document types and party identities in source text."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain, islice
from typing import Literal

_TITLES = {
    "master service agreement": "MSA",
    "master services agreement": "MSA",
    "statement of work": "SOW",
    "non-disclosure agreement": "NDA",
    "non disclosure agreement": "NDA",
    "nondisclosure agreement": "NDA",
    "mutual non-disclosure agreement": "NDA",
    "mutual non disclosure agreement": "NDA",
    "mutual nondisclosure agreement": "NDA",
    "confidentiality agreement": "NDA",
    "mutual confidentiality agreement": "NDA",
    "purchase order": "PO",
    "amendment": "AMD",
    "license agreement": "LICENSE",
    "software license agreement": "LICENSE",
    "software license": "LICENSE",
    "contract": "CONTRACT",
    "service agreement": "CONTRACT",
    "services agreement": "CONTRACT",
}
_BANNERS = {"confidential", "private and confidential"}
_TITLE_HYPHENS = str.maketrans("‐‑", "--")
_DRAFT_MARKER = (
    r"(?:(?:working|discussion) draft|draft(?: copy| for [^()]+)?|not for execution|for reference only|reference copy)"
)
_DRAFT_EDGES = re.compile(rf"^(?:{_DRAFT_MARKER})[\s:–—-]+|[\s:–—(-]+(?:{_DRAFT_MARKER})\)?$")
_DRAFT_BANNER = re.compile(rf"{_DRAFT_MARKER}(?:\s*[-–—:]\s*{_DRAFT_MARKER})?")
_NUMBERED_HEADING = re.compile(r"(?P<title>.+) no\.? \d+")

_RECORD_QUALIFIER = r"(?:id|no\.?|number|ref(?:erence)?\.?)"
_RECORD_FIELD = (
    rf"(?:record(?:\s+{_RECORD_QUALIFIER})?|(?:doc(?:ument)?|contract|agreement)\s+{_RECORD_QUALIFIER})"
    r"(?:\s*[:=#]\s*|\s+)"
    r"(?P<record>(?=[a-z0-9./_-]{0,39}\d)[a-z0-9][a-z0-9./_-]{0,39})"
)
_COVER_RECORD = re.compile(_RECORD_FIELD, re.IGNORECASE)
_COVER_HEADER = re.compile(
    rf"(?:[\w.&'’ -]{{1,80}}(?:\s*[|/–—:]\s*|\s+-\s+)(?:[\w.&'’ -]{{1,60}}\s+)?)?{_RECORD_FIELD}",
    re.IGNORECASE,
)
_COVER_BUNDLE = re.compile(
    r"\b(?:cover sheet|cover page|transmittal|documents attached|attached documents|"
    r"list of attachments|enclosures?|draft)\b"
    r"|^attachments?\b",
    re.IGNORECASE,
)
_COVER_SECTION = re.compile(
    r"(?:^|[.;]\s+)(?:\d|table of contents\b|contents\b|(?:packet |document )?index\b|"
    r"(?:section|article|appendix|addendum|schedule|exhibit|annex|amendment)\b|"
    r"(?:terms|conditions|fees|pricing|payments?|obligations|definitions|signatures?|execution)\b|"
    r"(?:general provisions|scope of work|license grant)\b)",
    re.IGNORECASE,
)
_COVER_SUBTITLE = re.compile(r"[^\W\d_](?:[^\W\d_]|[ &/'’‑–—-]){0,79}")
_COVER_NOTE = re.compile(
    r"this (?:[a-z]+ ){0,3}(?:document|copy|packet|record) is "
    r"(?:a|an|the|issued|prepared|provided|retained|reproduced|distributed|maintained)\b",
    re.IGNORECASE,
)
_COVER_PARTIES_OR_DATE = re.compile(
    r"(?:the )?parties:?|(?:effective\s+)?date\s*[:=]\s*[a-z0-9, ./-]{1,40}", re.IGNORECASE,
)
_OPERATIVE_LANGUAGE = re.compile(r"\b(?:shall|must|will|hereby|agrees? to|undertakes? to)\b", re.IGNORECASE)

_SOURCE_LINE = re.compile(r"[^\r\n\f]*(?:\r\n|[\r\n\f]|\Z)")
_INVOICE_HEADINGS = {"invoice", "tax invoice"}
_INVOICE_NUMBER = re.compile(
    r"invoice (?:number|no\.?)\s*:\s*(?=[a-z0-9./_-]{0,39}[0-9])[a-z0-9][a-z0-9./_-]{0,39}", re.I,
)
_AMOUNT_DUE = re.compile(
    r"amount due\s*:\s*(?:[$€£]\s*|(?:USD|EUR|GBP)\s+)?"
    r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{2})?(?:\s+(?:USD|EUR|GBP))?", re.I,
)
_INVOICE_HEADER_FIELD = re.compile(r"(?:invoice date|due date|bill to|purchase order number)\s*:\s*\S.*", re.I)

_SUPPLY_ROLES = {"vendor", "supplier", "provider", "service provider"}
_SUPPLY_ROLE = r"(?:service\s+providers?|vendors?|suppliers?|providers?)"
_OTHER_ROLE = r"(?:customer|client|buyer|purchaser|counterparty|licensee|disclosing party|receiving party)"
_ROLE = rf"(?:{_SUPPLY_ROLE}|{_OTHER_ROLE})"
_ROLE_LABEL = rf"{_ROLE}(?:\s*(?:[/&,]|\band\b|\bor\b)\s*{_ROLE})*"
_SUPPLY_LABEL = re.compile(rf"\b{_SUPPLY_ROLE}\b", re.IGNORECASE)
_FIELD_PREFIX = r"(?:for\s+(?:the\s+)?)?"
_FIELD_KIND = r"(?:\s+(?:legal\s+(?:name|entity)|name))?"
_FIELD_DELIMITER = r"(?:\s*[:=：]\s*|\s+[–—-]\s+)"
_FIELD = re.compile(
    rf"{_FIELD_PREFIX}(?P<role>{_ROLE_LABEL}){_FIELD_KIND}(?:{_FIELD_DELIMITER}(?P<name>.*)|$)",
    re.IGNORECASE,
)
_FIELD_BREAK = re.compile(
    rf"(?:[,|;]\s*|(?<![ \t])(?:[ \t]{{2,}}|\t))(?={_FIELD_PREFIX}{_ROLE_LABEL}{_FIELD_KIND}{_FIELD_DELIMITER})",
    re.IGNORECASE,
)
_LABEL_WORD = r"[^\W_]+(?:[-‐‑][^\W_]+)*"
_LABELLED_FIELD = re.compile(rf"(?P<label>{_LABEL_WORD}(?:\s+{_LABEL_WORD})*)(?:{_FIELD_DELIMITER}(?P<value>.*))?")
_QUALIFIED_ROLE = re.compile(rf"\b{_ROLE}{_FIELD_KIND}$", re.IGNORECASE)
_PREAMBLE = re.compile(
    rf"(?:this (?:agreement|{'|'.join(map(re.escape, _TITLES))}) (?:(?:is|was) )?"
    r"(?:(?:made|entered into) (?:as of [^(),:;]+? )?)?)?"
    r"(?:by and )?(?:between|among)(?:\s*:\s*|\s+|$)",
    re.IGNORECASE,
)
_DEFINITION = re.compile(
    rf"(?P<name>[^()]+)\(\s*(?:the\s+)?(?P<quote>[\"'“‘])?(?:the\s+)?"
    rf"(?P<role>{_ROLE_LABEL})(?(quote)[\"'”’])\s*\)",
    re.IGNORECASE,
)
_DEFINITION_BREAK = re.compile(r"(?<=\))(?:\s*[,;]\s*(?:and\s+)?|\s+and\s+)", re.IGNORECASE)
_CONTINUED_PARTY = re.compile(r"and\s+", re.IGNORECASE)
_PARTY_CONTINUATION = re.compile(r"(?:and\b|or\b|[/|&,;]|[-–—•](?:\s|$))", re.IGNORECASE)
_PARTY_CONTEXT = re.compile(
    r"(?:\d+\.?\s+)?(?:the\s+)?parties:?|(?:effective\s+)?date\s*[:=]\s*.+|"
    r"(?:order|contract|agreement|document)\s+(?:no\.?|number|id)\s*[:=#]\s*.+",
    re.IGNORECASE,
)

_LEGAL_FORM = re.compile(
    r"(?<!\S)(?:L\.?L\.?[CP]\.?|Inc(?:orporated)?\.?|Corp(?:oration)?\.?|Co\.?|Company|"
    r"(?:(?:Pte|Pty)\.?\s+)?Ltd\.?|Limited|PLC|GmbH|AG|KG|Oy(?:j)?|AB|A/S|"
    r"S\.?A\.?R\.?L\.?|S\.?A\.?(?:S\.?)?|S\.?(?:R\.?)?L\.?|B\.?V\.?|N\.?V\.?)(?!\w)",
    re.IGNORECASE,
)
_NAME_BODY = re.compile(r"[^\W_](?:(?:[^\W_]|[\s.&'’‐‑-])*[^\W_])?")
_NAME_KEY_PUNCTUATION = str.maketrans("-‐‑", "   ", ".'’")
_ALTERNATIVE = re.compile(r"\bor\b", re.IGNORECASE)
_NAME_WORD = re.compile(r"[^\W_\d]+")
_NAME_PARTICLES = frozenset(
    "a af al and d da das de del della den der des di do dos du e et for für i la le of the und van von y".split()
)
_NON_NAME = re.compile(
    r"^(?:TBD|TBA|TBC|unknown|to be|refer to|see attached|as (?:stated|identified|shown) in)\b|"
    r"\b(?:on behalf of|acting for|care of|trading as|formerly known as|contact for)\b",
    re.IGNORECASE,
)


def _legal_name_parts(value: str) -> tuple[str, str] | None:
    name = value.strip()
    form = _LEGAL_FORM.search(name)
    # A final legal form is evidence for a complete name, not permission to take
    # the first entity from a field that contains qualifiers or other parties.
    if form is None or form.end() != len(name):
        return None
    body = name[:form.start()].rstrip().removesuffix(",").rstrip().removesuffix(".")
    if not _NAME_BODY.fullmatch(body) or _ALTERNATIVE.search(body) or _NON_NAME.search(body):
        return None
    words = _NAME_WORD.findall(body)
    if words and (len(words) == 1 or all(not w.islower() or w in _NAME_PARTICLES for w in words)):
        return body, form[0]
    return None


def _party_fields(line: str) -> tuple[tuple[str, str | None], ...]:
    if _FIELD.match(line):
        return tuple(
            (match["role"], match["name"])
            for part in _FIELD_BREAK.split(line)
            if (match := _FIELD.fullmatch(part.rstrip()))
        )

    prefix = _PREAMBLE.match(line) or _CONTINUED_PARTY.match(line)
    definitions = line[prefix.end():] if prefix else line
    if not _DEFINITION.match(definitions):
        return ()
    parts = _DEFINITION_BREAK.split(definitions.rstrip(".;"))
    matches = [_DEFINITION.match(part) for part in parts]
    complete = all(match and match.end() == len(part) for match, part in zip(matches, parts))
    return tuple((m["role"], m["name"] if complete else line) for m in matches if m)


def _heading(line: str) -> str:
    return " ".join(line.lower().translate(_TITLE_HYPHENS).split())


@dataclass(frozen=True)
class TypeEvidence:
    state: Literal["supported", "unsupported", "insufficient", "unreadable"]
    doc_type: str | None = None
    source_heading: str | None = None
    source_span: str | None = None

    @property
    def requires_review(self) -> bool:
        return self.state != "supported"

    def trace(self) -> dict:
        return {"state": self.state, "source_heading": self.source_heading, "source_span": self.source_span}


def _opening_rows(source: str) -> Iterator[tuple[str, int]]:
    limit = 1600
    for match in islice(_SOURCE_LINE.finditer(source, endpos=min(len(source), limit + 1)), 16):
        if match.end() > limit:
            break
        raw = match[0]
        if line := raw.strip():
            yield line, match.start() + len(raw) - len(raw.lstrip())
        if raw.endswith("\f"):
            break


def _supported_title(heading: str) -> str | None:
    title = _DRAFT_EDGES.sub("", heading)
    if numbered := _NUMBERED_HEADING.fullmatch(title):
        title = numbered["title"]
    return _TITLES.get(title)


def attribute_type(text: str, *, first_page: str | None = None) -> TypeEvidence:
    """Use the opening source only; a missing title does not establish an outside document."""
    if not any(char.isalnum() for char in text):
        return TypeEvidence("unreadable")

    source = text if first_page is None else first_page
    rows = _opening_rows(source)
    first, start = next(((line, pos) for line, pos in rows if _heading(line) not in _BANNERS), ("", 0))
    has_letterhead = _COVER_HEADER.fullmatch(first) and not (_COVER_BUNDLE.search(first) or _COVER_SECTION.match(first))
    if has_letterhead:
        first, start = next(rows, ("", 0))
    heading = _heading(first)
    doc_type = _supported_title(heading)
    invoice = not has_letterhead and heading in _INVOICE_HEADINGS
    if not doc_type and not invoice:
        return TypeEvidence("insufficient")

    end = start + len(first)
    invoice_number = amount_due = False
    for line, pos in rows:
        name = _heading(line)
        other_type = _supported_title(name)
        if (other_type and other_type != doc_type) or name in _INVOICE_HEADINGS:
            return TypeEvidence("insufficient")
        if other_type:
            continue
        if invoice and _INVOICE_NUMBER.fullmatch(line):
            if invoice_number:
                return TypeEvidence("insufficient")
            invoice_number = True
        elif invoice and _AMOUNT_DUE.fullmatch(line):
            if amount_due:
                return TypeEvidence("insufficient")
            amount_due = True
        elif (_FIELD.match(line) or _COVER_RECORD.fullmatch(line) or _COVER_PARTIES_OR_DATE.fullmatch(line)
              or (invoice and _INVOICE_HEADER_FIELD.fullmatch(line))):
            continue
        else:
            break
        end = pos + len(line)

    if doc_type:
        return TypeEvidence("supported", doc_type, first, first)
    if invoice_number and amount_due:
        return TypeEvidence("unsupported", source_heading=first, source_span=source[start:end])
    return TypeEvidence("insufficient")


def _nonempty_lines(text: str) -> Iterator[tuple[str, bool]]:
    page_start = False
    for raw in text.splitlines(keepends=True):
        if line := raw.strip():
            yield line, page_start
            page_start = False
        if raw.endswith("\f"):
            page_start = True


def _cover_party_block(lines: Iterator[tuple[str, bool]], record: str) -> list[tuple[str, bool]] | None:
    """Consume the bounded cover prologue, stopping at one adjacent pair of direct fields."""
    rows = []
    roles = []
    in_note = False
    for line, page_start in islice(lines, 12):
        if page_start:
            return None
        if _FIELD.match(line):
            for field in _FIELD_BREAK.split(line):
                match = _FIELD.fullmatch(field.rstrip())
                if not match or match.start("role") or not match["name"]:
                    return None
                roles.append(" ".join(match["role"].lower().split()))
            rows.append((line, page_start))
            if len(roles) >= 2:
                if len(roles) == 2 and sum(role in _SUPPLY_ROLES for role in roles) == 1 and any(
                    re.fullmatch(_OTHER_ROLE, role) for role in roles
                ):
                    return rows
                return None
            continue

        heading = _heading(line)
        if (
            rows or heading in _TITLES or _DRAFT_BANNER.fullmatch(heading)
            or _DRAFT_EDGES.sub("", heading) in _TITLES
            or _COVER_BUNDLE.search(line) or _COVER_SECTION.search(line) or _OPERATIVE_LANGUAGE.search(line)
        ):
            return None
        if metadata := _COVER_RECORD.fullmatch(line):
            if metadata["record"].casefold() != record.casefold():
                return None
        elif not in_note and (
            _COVER_PARTIES_OR_DATE.fullmatch(line)
            or (_COVER_SUBTITLE.fullmatch(line) and (line.isupper() or line.istitle())
                and not _legal_name_parts(line) and not _QUALIFIED_ROLE.search(line))
        ):
            continue
        elif (_COVER_NOTE.match(line) or in_note) and (
            line[0].isalpha() and len(line) <= 200 and not _LABELLED_FIELD.fullmatch(line)
            and not _legal_name_parts(line)
        ):
            in_note = True
        else:
            return None
    return None


def explicit_identity(text: str) -> tuple[str, str] | None:
    """Return (type, legal vendor name), or defer if either is not explicit.

    A supported title must open the document or follow an identified letterhead.
    The letterhead path also needs an adjacent pair of explicit cover parties.
    Later titles and party declarations can contradict either path.

    This compares spellings, not corporate identities. It cannot verify
    aliases, affiliations, registration, or a selection or contradiction
    outside the supplied text. Unclear declarations defer to the caller.
    """
    lines: Iterator[tuple[str, bool]] = _nonempty_lines(text)
    first = next((line for line, _ in lines if _heading(line) not in _BANNERS), "")
    title = _heading(first)
    doc_type = _TITLES.get(title)
    running_header = None
    if doc_type is None:
        header = _COVER_HEADER.fullmatch(first)
        if not header or _COVER_BUNDLE.search(first) or _COVER_SECTION.match(first):
            return None
        title_line, page_start = next(lines, ("", False))
        doc_type = _TITLES.get(_heading(title_line))
        if page_start or doc_type is None:
            return None
        rows = _cover_party_block(lines, header["record"])
        if rows is None:
            return None
        lines = chain(rows, lines)
        running_header = title

    block = "opening"
    vendor = None
    vendor_key = None
    other_parties = set()
    pending_role = None
    after_party = False
    below_running_header = False
    for line, page_start in lines:
        heading = _heading(line)
        if (
            heading in _TITLES
            or _DRAFT_BANNER.fullmatch(heading)
            or _DRAFT_EDGES.sub("", heading) in _TITLES
        ):
            return None
        if running_header is not None:
            if block == "opening" and _COVER_BUNDLE.search(line):
                return None
            if heading == running_header:
                if pending_role is not None:
                    return None
                if block == "opening":
                    block = "body"
                after_party = False
                below_running_header = True
                continue
        page_start = page_start or below_running_header
        below_running_header = False
        if page_start and (numbered := _NUMBERED_HEADING.fullmatch(heading)) and numbered["title"] in _TITLES:
            if pending_role is not None:
                return None
            block = "second"
            after_party = False
            continue

        fields = _party_fields(line)
        if pending_role is not None:
            if fields or _PARTY_CONTINUATION.match(line):
                return None
            fields = ((pending_role, line),)
            pending_role = None
        if not fields:
            if not (_PARTY_CONTEXT.fullmatch(line) or _PREAMBLE.fullmatch(line)):
                near_party = block != "body" or after_party
                if near_party and (_PARTY_CONTINUATION.match(line) or _legal_name_parts(line)):
                    return None
                if field := _LABELLED_FIELD.fullmatch(line):
                    value = field["value"]
                    if (near_party or value is not None) and _QUALIFIED_ROLE.search(field["label"]):
                        return None
                    if near_party and value and _legal_name_parts(value):
                        return None
                block = "body"
            after_party = False
            continue
        after_party = True
        for role, value in fields:
            role = " ".join(role.lower().split())
            supply = _SUPPLY_LABEL.search(role)
            if supply and role not in _SUPPLY_ROLES:
                return None
            if not value:
                if len(fields) != 1:
                    return None
                pending_role = role
                continue
            if not (parts := _legal_name_parts(value)):
                return None
            body, form = parts
            name_key = (
                " ".join(body.lower().translate(_NAME_KEY_PUNCTUATION).split()),
                " ".join(form.lower().replace(".", "").split()),
            )
            if not supply:
                other_parties.add(name_key)
                continue
            if block == "second" or (vendor is None and block != "opening"):
                return None
            if vendor_key is not None and name_key != vendor_key:
                return None
            if vendor is None:
                vendor, vendor_key = value.strip(), name_key

    if vendor is None or vendor_key in other_parties or pending_role is not None:
        return None
    return doc_type, vendor
