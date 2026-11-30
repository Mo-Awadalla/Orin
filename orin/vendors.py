"""Vendor attribution from the source's own party roles.

The vendor is the party that supplies goods, services or licensed rights.
`attribute_vendor` only accepts that party when the source assigns a supply
role to exactly one entity and gives that entity no buyer-side role. It reads
explicit role declarations (defined terms, labelled fields, role columns) and
never infers a side from a party's position, the document title, a model guess
or where the file is stored and what it is called.
"""
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from .identity import (
    _ALTERNATIVE,
    _LEGAL_FORM,
    _NAME_BODY,
    _NAME_KEY_PUNCTUATION,
    _NAME_PARTICLES,
    _NAME_WORD,
    _NON_NAME,
    _legal_name_parts,
)
from .page_layout import PageWord
from .source_sections import operative_text


class Side(Enum):
    SUPPLY = "supply"
    RECEIVE = "receive"
    NEUTRAL = "neutral"


_ROLE_SIDES = {
    "vendor": Side.SUPPLY, "supplier": Side.SUPPLY, "seller": Side.SUPPLY, "provider": Side.SUPPLY,
    "service provider": Side.SUPPLY, "contractor": Side.SUPPLY, "subcontractor": Side.SUPPLY,
    "consultant": Side.SUPPLY, "licensor": Side.SUPPLY, "lessor": Side.SUPPLY, "manufacturer": Side.SUPPLY,
    "carrier": Side.SUPPLY,
    "supplying party": Side.SUPPLY, "selling party": Side.SUPPLY, "providing party": Side.SUPPLY,
    "customer": Side.RECEIVE, "client": Side.RECEIVE, "buyer": Side.RECEIVE, "purchaser": Side.RECEIVE,
    "licensee": Side.RECEIVE, "lessee": Side.RECEIVE, "ordering party": Side.RECEIVE,
    "purchasing party": Side.RECEIVE, "buying party": Side.RECEIVE,
    # Present in the lexicon so a declared party is known, never so it gains a side.
    "company": Side.NEUTRAL, "party a": Side.NEUTRAL, "party b": Side.NEUTRAL, "counterparty": Side.NEUTRAL,
    "disclosing party": Side.NEUTRAL, "receiving party": Side.NEUTRAL, "discloser": Side.NEUTRAL,
    "recipient": Side.NEUTRAL, "affiliate": Side.NEUTRAL,
}
_ROLE = "|".join(r"\s+".join(map(re.escape, role.split())) for role in sorted(_ROLE_SIDES, key=len, reverse=True))
_ROLE_TERM = re.compile(rf"(?:the\s+)?(?P<role>{_ROLE})s?", re.IGNORECASE)
_LABEL = (
    rf"(?:for\s+(?:the\s+)?)?(?:(?P<qualifier>[^\W\d_]\w*)(?:\s+|-))??(?P<roles>(?:{_ROLE})s?"
    rf"(?:\s*(?:/|&|,|\band\b|\bor\b)\s*(?:{_ROLE})s?)*)(?:\s+(?:legal\s+)?(?:name|entity))?"
)
_BARE_LABEL = rf"(?:for\s+(?:the\s+)?)?(?:{_ROLE})s?(?:\s+(?:legal\s+)?(?:name|entity))?"
_DELIMITER = r"\s*(?P<colon>[:=：])\s*|\s+[–—-]\s+"
_FIELD = re.compile(rf"(?P<label>{_LABEL})(?:{_DELIMITER})(?P<value>.*)", re.IGNORECASE)
_FIELD_HEAD = re.compile(rf"{_LABEL}(?:{_DELIMITER})", re.IGNORECASE)
# Another field starts after a column gap or separator, or after a word before a `Role:` label.
_NEXT_FIELD = re.compile(
    rf"(?:\t|\s{{2,}}|\s*[|;]\s*)(?=[^\W\d_][\w -]{{0,40}}?(?:{_DELIMITER}))"
    rf"|(?<=[\w.)])\s+(?={_BARE_LABEL}\s*[:=：])",
    re.IGNORECASE,
)
_STACKED_LABEL = re.compile(rf"(?P<label>{_LABEL})\s*(?P<colon>[:：])?", re.IGNORECASE)
_UNPUNCTUATED_FIELD = re.compile(rf"(?P<role>{_ROLE})\s+(?P<value>.+)", re.IGNORECASE)
_SIGNER_DETAIL = re.compile(
    r"^(?:title\s*[:–-]|(?:chief|senior|executive|finance|managing|operations|general)\b.*"
    r"\b(?:officer|director|manager|counsel|president)\b|(?:director|manager|president|signatory)\s*$)", re.I,
)
_HEADER_GAP = re.compile(r"\s*\|\s*|\s+")
_QUALIFIERS_IGNORED = frozenset({"for", "the"})
# Modifiers that place the labelled party outside the transaction the document records: a past or
# future holder of the role, a contingency, a part or a negation. Any other modifier ("quoted",
# "contracted") only describes the party that holds the role here.
_OUT_OF_SCOPE = frozenset({
    "former", "previous", "prior", "past", "old", "outgoing", "incumbent", "existing", "original",
    "new", "incoming", "successor", "replacement", "substitute", "future",
    "proposed", "prospective", "potential", "possible", "candidate", "intended",
    "alternate", "alternative", "backup", "other", "additional", "secondary", "sub", "co",
    "non", "excluded", "rejected", "unsuccessful", "disqualified", "terminated", "affiliated", "parent",
})
# A field followed by "or ..." or by a bare second entity was not a complete declaration.
_CONTINUATION = re.compile(r"(?:or|and)\b|[/&]", re.IGNORECASE)
# A schedule heading line, but not a contents entry ending in a page number or dot leader.
_SCHEDULE = re.compile(
    r"(?m)^[ \t]*(?:schedule|exhibit|annex|appendix|attachment)\s+[A-Z0-9]{1,4}\b(?![^\n]*(?:\d|\.{3,})[ \t]*$)",
    re.IGNORECASE,
)

_APPOSITIVE = re.compile(
    r"(?:,\s*|\s+)(?=(?:a|an)\s+[^\W\d_])"
    r"|(?:,\s*|\s+)(?=(?:having|whose|located|organi[sz]ed|incorporated|registered|acting)\b)"
    r"|,\s+(?=(?:with|its)\b)|\s+(?=with\s+(?:a|an|its)\s)"
    r"|\s+(?=and\s+its\s+(?:subsidiaries|affiliates)\b)"
    r"|,\s+(?=on\s+behalf\s+of\s+itself\b)"
)
_GENERIC_WORDS = frozenset({"party", "parties", "agreement", "contract", "document", "page", "section"})
_UNDERSCORES = re.compile(r"[_.\s]*")

_DEFINITION = re.compile(
    r"\(\s*(?:hereinafter\s+(?:(?:referred\s+to|defined)\s+as\s+|called\s+)?)?(?P<terms>[^()]{1,100}?)\s*\)"
    r"|,?\s+hereinafter\s+(?:(?:referred\s+to|defined)\s+as|called)\s+(?P<named>(?:the\s+)?[\"“][^\"”]{1,40}[\"”])",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"[\"“”‘'](?P<term>[^\"“”’']{1,40})[\"“”’']")
_ANCHOR = re.compile(
    r"\)|[\"”]\s*,?\s*(?=and\b)|\b(?:by\s+and\s+)?(?:between|among)\b\s*:?|\n\s*\n", re.IGNORECASE
)
_SEGMENT_LEAD = re.compile(r"^[\s,;:]*(?:and\b[\s,:]*)?", re.IGNORECASE)
_PARTY_LINE = re.compile(r"(?im)^[ \t]*(?:and|between|among)[ \t]*:[ \t]*|^[ \t]*and[ \t]*(?=\r?$)")
_ADDRESS = re.compile(
    r"\b(?:registered (?:office|address)|principal place of business|head office|address at|located at|"
    r"represented by|suite|floor|street|road|avenue|boulevard)\b", re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class PartyClaim:
    """One source statement assigning a role to a named party, or to no readable single party."""
    name: Optional[str]
    role: str
    side: Side
    origin: str
    source: str
    in_schedule: bool = False


class Evidence(Enum):
    GROUNDED = "grounded"
    INCOMPATIBLE = "incompatible"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class VendorAttribution:
    state: Evidence
    vendor: Optional[str]
    claims: tuple[PartyClaim, ...]
    reason: str

    def trace(self) -> dict:
        return {
            "state": self.state.value, "reason": self.reason,
            "claims": [
                {"name": c.name, "role": c.role, "side": c.side.value, "origin": c.origin,
                 "in_schedule": c.in_schedule, "source": c.source}
                for c in self.claims
            ],
        }


def _role_key(role: str) -> str:
    return " ".join(role.lower().split())


def _side(role: str) -> Side:
    role = _role_key(role)
    return _ROLE_SIDES.get(role) or _ROLE_SIDES[role.removesuffix("s")]


def party_key(name: str) -> tuple[str, str]:
    form = _LEGAL_FORM.search(name)
    if form is not None and form.end() == len(name.rstrip()):
        body, suffix = name[:form.start()], form[0]
    else:
        body, suffix = name, ""
    body = body.rstrip(" ,.")
    return (
        " ".join(body.lower().translate(_NAME_KEY_PUNCTUATION).split()),
        " ".join(suffix.lower().replace(".", "").split()),
    )


def _party_name(value: str, *, require_form: bool = False) -> Optional[str]:
    """Return one party's source spelling, or None for anything that is not a single named party.

    A name without a legal form needs at least two capitalised words, so a lone
    placeholder or column cell ("None", "Pending", "Yes") is never a party.
    """
    value = " ".join(value.split())
    if cut := _APPOSITIVE.search(value):
        value = value[:cut.start()]
    value = value.strip(" ,;:")
    if re.search(r"\s[–—-]\s", value):
        return None
    if parts := _legal_name_parts(value):
        return None if _LEGAL_FORM.search(parts[0]) else value
    if require_form:
        return None
    body = value.rstrip(".")
    if (not _NAME_BODY.fullmatch(body) or _ALTERNATIVE.search(body) or _NON_NAME.search(body)
            or _LEGAL_FORM.search(body) or re.search(r"\band\b", body, re.IGNORECASE)):
        return None
    words = _NAME_WORD.findall(body)
    if not 2 <= len(words) <= 8 or words[0].islower() or any(
        w.islower() and w not in _NAME_PARTICLES for w in words
    ):
        return None
    significant = [w.lower() for w in words if w.lower() not in _NAME_PARTICLES]
    if all(w in _GENERIC_WORDS or w.removesuffix("s") in _ROLE_SIDES for w in significant):
        return None
    return body


@dataclass(frozen=True, slots=True)
class _Label:
    """A role label: its roles, and the one word that qualifies them, if any."""
    roles: tuple[str, ...]
    qualifier: Optional[str] = None


def _label(match: re.Match) -> _Label:
    roles = tuple(_role_key(m[0]) for m in re.finditer(_ROLE, match["roles"], re.IGNORECASE))
    qualifier = (match["qualifier"] or "").lower() or None
    return _Label(roles, None if qualifier in _QUALIFIERS_IGNORED else qualifier)


def _claims_for(label: _Label, name, origin, source) -> list[PartyClaim]:
    """A supply role qualified as outside this transaction (former, proposed, another role's) cannot
    name the supplier, only contest it."""
    qualifier = label.qualifier
    outside = qualifier is not None and (qualifier in _OUT_OF_SCOPE or qualifier.removesuffix("s") in _ROLE_SIDES)
    return [
        PartyClaim(
            None if outside and _side(role) is Side.SUPPLY else name,
            f"{qualifier} {role}" if qualifier else role, _side(role), origin, source,
        )
        for role in label.roles
    ]


def _field_claims(line: str, following: str) -> list[PartyClaim]:
    """Read `Role: Name` fields; the line must open with one.

    A dash is accepted as a delimiter only before a legal entity name, so a
    title such as "Supplier - Customer Data Addendum" declares nothing.
    """
    head = _FIELD_HEAD.match(line)
    if head is None:
        return []
    claims = []
    bounds = [0, *(m.start() for m in _NEXT_FIELD.finditer(line, head.end())), len(line)]
    for begin, end in zip(bounds, bounds[1:]):
        part = line[begin:end].strip(" \t|;")
        if (field := _FIELD.fullmatch(part)) is None or _UNDERSCORES.fullmatch(value := field["value"].strip()):
            continue
        if end == len(line) and _LEGAL_FORM.fullmatch(following):
            value = f"{value} {following}"  # A legal form wrapped onto the next line.
        name = _party_name(value, require_form=not field["colon"])
        if name is None and not field["colon"]:
            continue
        claims += _claims_for(_label(field), name, "field", part)
    return claims


def _header_labels(line: str) -> Optional[list[_Label]]:
    """Return the labels of a row made only of two or more role labels."""
    labels, pos = [], 0
    while pos < len(line):
        cell = _STACKED_LABEL.match(line, pos)
        if cell is None:
            return None
        labels.append(_label(cell))
        pos = cell.end()
        if gap := _HEADER_GAP.match(line, pos):
            pos = gap.end()
    return labels if len(labels) >= 2 else None


# A column whose entity cannot be told apart from its neighbour's, unlike a column with no entity (None).
_UNREAD = "<unread>"


def _text_columns(labels: list[_Label], row: str) -> Optional[list[Optional[str]]]:
    """Split a merged column row into legal entities; several possible splits leave every column unread."""
    if len(labels) != 2:
        return None
    words = row.split()
    splits = []
    for i in range(1, len(words)):
        left = _party_name(" ".join(words[:i]), require_form=True)
        right = _party_name(" ".join(words[i:]), require_form=True)
        if left and right:
            splits.append([left, right])
    if len(splits) > 1:
        return [_UNREAD, _UNREAD]
    return splits[0] if splits else None


def _layout_lines(words: Sequence[PageWord]) -> list[list[PageWord]]:
    lines: list[list[PageWord]] = []
    for word in sorted(words, key=lambda w: (w.top, w.x0)):
        center = (word.top + word.bottom) / 2
        if lines and lines[-1][0].top <= center <= lines[-1][0].bottom:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w.x0) for line in lines]


def _cells(line: list[PageWord]) -> list[list[PageWord]]:
    """Split a line where the horizontal gap is wider than two line heights."""
    height = max(w.bottom - w.top for w in line)
    cells = [[line[0]]]
    for prev, word in zip(line, line[1:]):
        if word.x0 - prev.x1 > 2 * height:
            cells.append([word])
        else:
            cells[-1].append(word)
    return cells


def _cell_text(cell: list[PageWord]) -> str:
    return " ".join(w.text for w in cell)


def _rows_beneath(lines: list[list[PageWord]], i: int, starts: list[float], height: float) -> list[list[str]]:
    """Up to two rows of cell text under line i, split into the columns that open at `starts`.

    Cells wholly left of the first column belong to another column of the page; a cell
    crossing a column edge is prose, which ends the rows.
    """
    rows: list[list[str]] = []
    bottom = max(w.bottom for w in lines[i])
    for below in lines[i + 1:i + 3]:
        if min(w.top for w in below) - bottom > 2 * height:
            break
        placed = ["" for _ in starts]
        for cell in _cells(below):
            if cell[-1].x1 <= starts[0] - height:
                continue
            if cell[0].x0 < starts[0] - height:
                return rows
            column = max(j for j, x in enumerate(starts) if cell[0].x0 >= x - height)
            if column + 1 < len(starts) and cell[-1].x1 > starts[column + 1] - height:
                return rows
            placed[column] = f"{placed[column]} {_cell_text(cell)}".strip()
        rows.append(placed)
        bottom = max(w.bottom for w in below)
    return rows


class _Layout:
    """Located lines of the pages read, loaded one page at a time only when a label needs geometry."""

    def __init__(self, pages: Iterable[Sequence[PageWord]]):
        self._unread = iter(pages)
        self._pages: list[list[list[PageWord]]] = []
        self._asked: Counter = Counter()

    def _lines(self) -> Iterator[list[list[PageWord]]]:
        yield from self._pages
        for words in self._unread:
            lines = _layout_lines(words)
            text = operative_text("\n".join(_cell_text(row) for row in lines))
            self._pages.append([row for row, label in zip(lines, text.split("\n")) if label.strip()])
            yield self._pages[-1]

    def beneath(self, labels: list[_Label]) -> Optional[list[Optional[str]]]:
        """Name the entity directly under each label cell of the matching located row.

        The n-th request for the same labels reads their n-th row. Beside another cell a label
        heads a column whose edges bound its value. A label alone on its line bounds its value
        only as an aligned block of one entity set apart from what follows; otherwise geometry
        settles nothing and the caller reads the text. None means no such row was located.
        """
        skip = self._asked[tuple(labels)]
        self._asked[tuple(labels)] += 1
        for lines in self._lines():
            for i, line in enumerate(lines):
                cells = _cells(line)
                located = [(j, _label(m)) for j, cell in enumerate(cells)
                           if (m := _STACKED_LABEL.fullmatch(_cell_text(cell)))]
                if [label for _, label in located] != labels:
                    continue
                if skip:
                    skip -= 1
                    continue
                height = max(w.bottom - w.top for w in line)
                rows = _rows_beneath(lines, i, [cell[0].x0 for cell in cells], height)
                if len(cells) >= 2:
                    return [_party_name(_column_value(rows, j)) for j, _ in located]
                wrapped = len(rows) > 1 and bool(_LEGAL_FORM.fullmatch(rows[1][0]))
                last, rest = lines[i + 1 + wrapped] if rows else None, lines[i + 2 + wrapped:]
                if last and (not rest or min(w.top for w in rest[0]) - max(w.bottom for w in last) > 1.5 * height):
                    return [_party_name(_column_value(rows, 0))]
                return None
        return None


def _column_value(rows: list[list[str]], column: int) -> str:
    """The first row's text in a column, with a legal form wrapped onto the second row."""
    first = rows[0][column] if rows else ""
    wrapped = rows[1][column] if len(rows) > 1 else ""
    if wrapped and _SIGNER_DETAIL.match(wrapped) and not _party_name(first, require_form=True):
        return ""
    return f"{first} {wrapped}" if wrapped and _LEGAL_FORM.fullmatch(wrapped) else first


def _line_claims(text: str, pages: Iterable[Sequence[PageWord]]) -> list[tuple[int, PartyClaim]]:
    lines = [(m.start(), m[0].strip()) for m in re.finditer(r"[^\r\n\f\v]+", text) if m[0].strip()]
    found = []
    layout = _Layout(pages)
    pending = None
    standalone_entities = None
    for index, (offset, line) in enumerate(lines):
        following = lines[index + 1][1] if index + 1 < len(lines) else ""
        if pending is not None:
            label, colon, heading = pending
            pending = None
            if name := _party_name(line, require_form=not colon):
                found += [(offset, c) for c in _claims_for(label, name, "field", f"{heading} / {line}")]
                continue
        if labels := _header_labels(line):
            names, origin = layout.beneath(labels), "layout column"
            if names is None:
                names, origin = _text_columns(labels, following), "text column"
            for label, name in zip(labels, names or ()):
                if name is not None:
                    name = None if name is _UNREAD else name
                    found += [(offset, c) for c in _claims_for(label, name, origin, f"{line} / {following}")]
        elif claims := _field_claims(line, following):
            second = _party_name(following, require_form=True)
            if _CONTINUATION.match(following) or second and any(
                c.name and party_key(c.name) != party_key(second) for c in claims
            ):
                claims = [PartyClaim(None, c.role, c.side, c.origin, f"{c.source} / {following}")
                          if c.side is Side.SUPPLY else c for c in claims]
            found += [(offset, c) for c in claims]
        elif stacked := _STACKED_LABEL.fullmatch(line):
            label = _label(stacked)
            if (names := layout.beneath([label])) is None:
                pending = (label, bool(stacked["colon"]), line)
            elif names[0] is not None:
                found += [(offset, c) for c in _claims_for(label, names[0], "layout field", f"{line} / {names[0]}")]
        elif unpunctuated := _UNPUNCTUATED_FIELD.fullmatch(line):
            if name := _party_name(unpunctuated["value"], require_form=True):
                if standalone_entities is None:
                    standalone_entities = {
                        party_key(entity) for _, row in lines
                        if (entity := _party_name(row.lstrip("'\"‘’“”"), require_form=True))
                    }
                if party_key(name) in standalone_entities:
                    label = _Label((_role_key(unpunctuated["role"]),))
                    found += [(offset, c) for c in _claims_for(label, name, "corroborated field", line)]
    return found


def _definition_claims(text: str) -> list[tuple[int, PartyClaim]]:
    """Read `Name (the "Role")` and `Name, hereinafter called the "Role"` definitions of named parties."""
    found = []
    # Same length as text, so offsets stay valid, but a definition may wrap inside its parentheses.
    flat = re.sub(r"\([^()]*\)", lambda m: re.sub(r"\s", " ", m[0]), text)
    for definition in _DEFINITION.finditer(flat):
        declared = definition["terms"] or definition["named"]
        terms = [m["term"] for m in _QUOTED.finditer(declared)] or [declared]
        roles = [role["role"] for term in terms if (role := _ROLE_TERM.fullmatch(" ".join(term.split()).rstrip(".,")))]
        if not roles:
            continue
        before = flat[max(0, definition.start() - 300):definition.start()]
        anchors = list(_ANCHOR.finditer(before))
        anchored = before[anchors[-1].end():] if anchors else ""
        segments = [anchored, before.split("\n")[-1]]
        if party_lines := list(_PARTY_LINE.finditer(before)):
            segments.append(before[party_lines[-1].end():])
        name = next((n for s in segments if (n := _party_name(_SEGMENT_LEAD.sub("", s)))), None)
        if name is None:
            for segment in segments:
                rows = [line.strip() for line in _SEGMENT_LEAD.sub("", segment).splitlines() if line.strip()]
                if (len(rows) < 2 or not any(_ADDRESS.search(line) for line in rows[1:])
                        or any(_LEGAL_FORM.search(line) for line in rows[1:])):
                    continue
                if name := _party_name(rows[0], require_form=True):
                    break
        if name:
            source = " ".join((name + definition[0]).split())
            label = _Label(tuple(_role_key(role) for role in roles))
            found += [(definition.start(), c) for c in _claims_for(label, name, "definition", source)]
    return found


def attribute_vendor(text: str, pages: Iterable[Sequence[PageWord]] = ()) -> VendorAttribution:
    """Resolve the supplying party from the source's own role declarations.

    `pages` lazily yields located words for the pages that were read; it is
    consumed only where a role label needs its column or block geometry.
    """
    text = operative_text(text or "")
    located = sorted(_line_claims(text, pages) + _definition_claims(text), key=lambda item: item[0])
    # Parties are declared before schedules; a contents list ahead of the declarations is not a schedule.
    first = located[0][0] if located else len(text)
    schedule = next((m.start() for m in _SCHEDULE.finditer(text, first)), len(text))
    claims = tuple(
        PartyClaim(c.name, c.role, c.side, c.origin, c.source, offset >= schedule) for offset, c in located
    )

    def result(state, vendor, reason):
        return VendorAttribution(state, vendor, claims, reason)

    supply = [c for c in claims if c.side is Side.SUPPLY]
    if any(c.name is None for c in supply):
        return result(Evidence.INCOMPATIBLE, None, "a supply role names no single readable party")
    suppliers: dict[tuple[str, str], str] = {}
    for claim in supply:
        suppliers.setdefault(party_key(claim.name), claim.name)
    if len(suppliers) > 1:
        return result(Evidence.INCOMPATIBLE, None, "more than one party has a supply role")
    if not suppliers:
        return result(Evidence.NONE, None, "no party has a supply role")
    (key, name), = suppliers.items()
    if any(c.side is Side.RECEIVE and c.name and party_key(c.name) == key for c in claims):
        return result(Evidence.INCOMPATIBLE, None, "the supplier also has a buyer-side role")
    letters = re.sub(r"\W", "", key[0])
    if any(c.name is None and letters in re.sub(r"\W", "", c.source.lower()) for c in claims):
        return result(Evidence.INCOMPATIBLE, None, "an unreadable declaration may name the supplier in another role")
    if all(c.in_schedule for c in supply):
        return result(Evidence.INCOMPATIBLE, None, "a supply role appears only inside a schedule or exhibit")
    return result(Evidence.GROUNDED, name, "one party has a supply role")
