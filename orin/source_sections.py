"""Bounded source ranges that are labelled as illustrative rather than operative."""
import re

_CUE = re.compile(
    r"^(?:(?:exhibit|schedule|appendix)\s+[A-Z0-9]+\s*[-:–—]\s*)?"
    r"(?:example|sample|specimen|illustration)(?:\b|\s*[:：])|"
    r"^(?:for reference only|for illustrative purposes only|illustrative purposes only)\s*[:.]?$",
    re.I,
)
_BOUNDARY = re.compile(
    r"^(?:\d+(?:\.\d+)*[.)]\s+|(?:article|section|schedule|exhibit|appendix|annex)\s+"
    r"[A-Z0-9]+\b|end of (?:the )?(?:example|sample|specimen)\b)", re.I,
)


def illustrative_ranges(text: str) -> tuple[tuple[int, int], ...]:
    """Return cue-led ranges, ending at the next structural heading or end of source."""
    lines = list(re.finditer(r"[^\r\n]*(?:\r?\n|$)", text))
    ranges = []
    active = False
    start = end = 0
    for match in lines:
        line = match[0].strip()
        if not line:
            continue
        if active and _BOUNDARY.match(line):
            ranges.append((start, match.start()))
            active = False
        if not active and _CUE.match(line):
            start, active = match.start(), True
        if active:
            end = match.end()
    if active:
        ranges.append((start, end))
    return tuple(ranges)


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
