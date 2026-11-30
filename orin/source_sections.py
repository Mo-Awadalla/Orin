"""Bounded source ranges that are labelled as illustrative rather than operative."""
import re
from typing import NamedTuple

_CUE = re.compile(
    r"^(?:(?:exhibit|schedule|appendix)\s+[A-Z0-9]+\s*[-:–—]\s*)?"
    r"(?:example|sample|specimen|illustration)(?:\b|\s*[:：])|"
    r"^(?:for reference only|for illustrative purposes only|illustrative purposes only)\s*[:.]?$",
    re.I,
)
class IllustrativeContext(NamedTuple):
    active: bool = False
    has_content: bool = False


_NUMBERED_HEADING = re.compile(r"^(?P<number>\d+(?:\.\d+)*[.)])\s+(?P<title>.+)$")
_NESTED_EXAMPLE_HEADING = re.compile(
    r"^(?:signers?|parties|signatures?|suppliers?|customers?|buyers?|sellers?|vendors?|clients?)\b",
    re.I,
)
_BOUNDARY = re.compile(
    r"^(?:(?:article|section|schedule|exhibit|appendix|annex)\s+[A-Z0-9]+\b|"
    r"end of (?:the )?(?:example|sample|specimen)\b)", re.I,
)


def _ranges_and_state(text: str, context: IllustrativeContext):
    lines = list(re.finditer(r"[^\r\n]*(?:\r?\n|$)", text))
    ranges = []
    active = context.active
    has_content = context.has_content
    start = 0
    end = 0
    for match in lines:
        line = match[0].strip()
        if not line:
            continue
        numbered = _NUMBERED_HEADING.match(line)
        nested = numbered and _NESTED_EXAMPLE_HEADING.match(numbered["title"])
        boundary = bool(_BOUNDARY.match(line)) or (
            numbered is not None and (has_content or not nested)
        )
        if active and boundary:
            ranges.append((start, match.start()))
            active = False
            has_content = False
        if not active and _CUE.match(line):
            start, active = match.start(), True
            has_content = False
        if active:
            end = match.end()
            if not _CUE.match(line) and not nested:
                has_content = True
    if active:
        ranges.append((start, end))
    return tuple(ranges), IllustrativeContext(active, has_content)


def illustrative_ranges(
    text: str, context: IllustrativeContext = IllustrativeContext(),
) -> tuple[tuple[int, int], ...]:
    """Return illustrative ranges while carrying open sample scope across pages."""
    return _ranges_and_state(text, context)[0]


def illustrative_state(
    text: str, context: IllustrativeContext = IllustrativeContext(),
) -> IllustrativeContext:
    """Return the sample-section state at the end of this source text."""
    return _ranges_and_state(text, context)[1]




def operative_text(text: str) -> str:
    """Blank illustrative ranges while preserving newlines and source offsets."""
    ranges = illustrative_ranges(text)
    if not ranges:
        return text
    chars = list(text)
    for start, end in ranges:
        for i in range(start, end):
            if chars[i] not in "\r\n":
                chars[i] = " "
    return "".join(chars)
