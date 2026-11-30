"""Bounded source ranges that are labelled as illustrative rather than operative."""
import re
from typing import NamedTuple

_CUE = re.compile(
    r"^(?:(?:exhibit|schedule|appendix)\s+[A-Z0-9]+\s*[-:–—]\s*)?"
    r"(?:example|sample|specimen|illustration)"
    r"(?:\s*(?:[:：]|$)|\s+(?:of\b|(?:certificate of completion|electronic signing record|"
    r"signatures?(?: (?:format|block|page))?|execution(?: (?:format|block|page))?|parties|party details)\s*[:.]?$))|"
    r"^(?:for reference only|for illustrative purposes only|illustrative purposes only)\s*[:.]?$",
    re.I,
)

class IllustrativeContext(NamedTuple):
    active: bool = False
    heading: tuple[int, ...] = ()


_NUMBERED_HEADING = re.compile(r"^(?P<number>\d+(?:\.\d+)*)(?:[.)])?\s+(?P<title>\D.+)$")
_END = re.compile(
    r"^(?:end of (?:the )?(?:example|sample|specimen|illustration)\b|"
    r"(?:actual|operative) (?:agreement|contract|party details|parties|execution|signatures?)\b)", re.I,
)


def _ranges_and_state(text: str, context: IllustrativeContext):
    lines = list(re.finditer(r"[^\r\n]*(?:\r?\n|$)", text))
    ranges = []
    active = context.active
    heading = context.heading
    start = 0
    end = 0
    for match in lines:
        line = match[0].strip()
        if not line:
            continue
        numbered = _NUMBERED_HEADING.match(line)
        number = tuple(map(int, numbered["number"].split("."))) if numbered else ()
        title = numbered["title"] if numbered else line
        cue = _CUE.match(title)
        peer = heading and number and len(number) <= len(heading) and number > heading
        if active and (_END.match(title) or peer):
            if match.start() > start:
                ranges.append((start, match.start()))
            active = False
            heading = ()
        if not active and cue:
            start, active, heading = match.start(), True, number
        if active:
            end = match.end()
    if active:
        ranges.append((start, end))
    return tuple(ranges), IllustrativeContext(active, heading)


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
