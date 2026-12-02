from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from sqlalchemy import Integer, column, func, select, values

from ..extensions import db
from ..models import Document, DocumentStatus, ScanStatus, User

if TYPE_CHECKING:
    from ..watches.sources import Comparison, SnapshotDocument


PASSAGE_SIZE = 1_200
PASSAGE_STRIDE = 800
MAX_SEARCH_RESULTS = 6
MAX_QUERY_TERMS = 8
WORDS = re.compile(r"[^\W_]+")
WatchVersion = Literal["before", "after"]


class Locator(TypedDict):
    document_id: int
    start: int
    version: NotRequired[WatchVersion]


@dataclass(frozen=True)
class Source:
    version: str
    name: str
    eligible: bool


def lock_owner_row(
    owner_id: int, tenant_id: int, *, exclusive: bool = False, nowait: bool = False,
) -> User | None:
    return db.session.scalar(
        select(User).where(User.id == owner_id, User.tenant_id == tenant_id)
        .with_for_update(read=not exclusive, nowait=nowait).execution_options(populate_existing=True)
    )


def lock_owner_state(
    owner_id: int, tenant_id: int, *, exclusive: bool = False, nowait: bool = False,
) -> bool | None:
    return db.session.scalar(
        select(User.is_active).where(
            User.id == owner_id, User.tenant_id == tenant_id,
        ).with_for_update(read=not exclusive, nowait=nowait)
    )


def lock_owner(owner_id: int, tenant_id: int) -> bool:
    return lock_owner_state(owner_id, tenant_id) is True


def lock_sources(tenant_id: int, ids: list[int]) -> dict[int, Source]:
    if not ids:
        return {}
    content_digest = func.encode(func.sha256(func.convert_to(Document.extracted_text, "UTF8")), "hex")
    has_text = func.btrim(Document.extracted_text, " \t\r\n") != ""
    rows = db.session.execute(select(
        Document.id, content_digest, Document.original_name, Document.status, Document.scan_status, has_text,
    ).where(Document.tenant_id == tenant_id, Document.id.in_(ids)).order_by(Document.id).with_for_update(read=True))
    sources = {}
    for doc_id, digest, name, status, scan, has_content in rows:
        version = hashlib.sha256(json.dumps([digest, name, status, scan]).encode("utf-8")).hexdigest()
        eligible = bool(has_content and status == DocumentStatus.COMPLETED and scan == ScanStatus.CLEAN)
        sources[doc_id] = Source(version, name, eligible)
    return sources


def versions(sources: dict[int, Source]) -> dict[str, str]:
    return {str(doc_id): source.version for doc_id, source in sources.items()}


def _eligible(tenant_id: int):
    return (
        Document.tenant_id == tenant_id, Document.status == DocumentStatus.COMPLETED,
        Document.scan_status == ScanStatus.CLEAN,
    )


def _load_passages(tenant_id: int, locators: set[tuple[int, int]]) -> dict[tuple[int, int], str]:
    if not locators:
        return {}
    requested = values(column("document_id", Integer), column("start", Integer), name="requested_passages").data(
        sorted(locators),
    )
    rows = db.session.execute(select(
        Document.id, requested.c.start, func.substring(Document.extracted_text, requested.c.start, PASSAGE_SIZE),
    ).select_from(Document).join(requested, Document.id == requested.c.document_id).where(*_eligible(tenant_id)))
    return {(doc_id, start): text for doc_id, start, text in rows if text}


def _read_passages(tenant_id: int, issued: dict[str, Locator]) -> dict[str, str]:
    locations = {ref: (locator["document_id"], locator["start"]) for ref, locator in issued.items()}
    passages = _load_passages(tenant_id, set(locations.values()))
    return {ref: passages[location] for ref, location in locations.items() if location in passages}


def _query_terms(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(WORDS.findall(query.lower())))[:MAX_QUERY_TERMS]


def _relevance(text: str, terms: tuple[str, ...]) -> tuple[int, int]:
    words = Counter(WORDS.findall(text.lower()))
    return -sum(term in words for term in terms), -sum(words[term] for term in terms)


def _search_passages(tenant_id: int, sources: dict[int, Source], query: str) -> list[Locator]:
    terms = _query_terms(query)
    eligible_ids = [doc_id for doc_id, source in sources.items() if source.eligible]
    if not terms or not eligible_ids:
        return []
    patterns = [(rf"\m{term}\M", 1) for term in terms]
    if len(terms) == 1:
        patterns.extend((patterns[0][0], occurrence) for occurrence in range(2, MAX_SEARCH_RESULTS + 1))
    rows = db.session.execute(select(Document.id, *(
        func.regexp_instr(Document.extracted_text, pattern, 1, occurrence, 0, "i")
        for pattern, occurrence in patterns
    )).where(Document.id.in_(eligible_ids), *_eligible(tenant_id)))
    candidates = {
        (doc_id, 1 + (position - 1) // PASSAGE_STRIDE * PASSAGE_STRIDE)
        for doc_id, *positions in rows for position in positions if position and position > 0
    }
    passages = _load_passages(tenant_id, candidates)

    def rank(item):
        (doc_id, start), text = item
        return *_relevance(text, terms), doc_id, start

    return [
        {"document_id": doc_id, "start": start}
        for (doc_id, start), _ in sorted(passages.items(), key=rank)[:MAX_SEARCH_RESULTS]
    ]


def _snapshot_segments(doc: SnapshotDocument):
    fields = [
        (f"{key.replace('_', ' ')}: ", value)
        for key, value in doc.items()
        if key not in {"document_id", "extracted_text", "review_notes"} and value
    ]
    for index, (label, value) in enumerate(fields, 1):
        yield label, value, "\n" if index < len(fields) else "\n\n"
    if not fields:
        yield "", "", "\n\n"
    yield "Review notes:\n", doc["review_notes"] or "", "\n\n"
    yield "Extracted text:\n", doc["extracted_text"], ""


def _snapshot_text(doc: SnapshotDocument) -> str:
    return "".join(label + value + separator for label, value, separator in _snapshot_segments(doc))


def _search_snapshot(comparison: Comparison, query: str) -> list[Locator]:
    prefix, separator, rest = query.partition(":")
    version = prefix.strip().lower()
    sides: tuple[WatchVersion, ...] = ("before", "after") if "before" in comparison else ("after",)
    browse = separator and version in {"before", "after"}
    if browse:
        sides = tuple(side for side in sides if side == version)
        query = rest
    terms = _query_terms(query)
    if not terms and not browse:
        return []

    pairs: dict[tuple[int, int], list[Locator]] = {}
    scores: dict[tuple[int, int], tuple[int, int]] = {}
    for side in sides:
        for doc in comparison[side]:
            doc_id = doc["document_id"]
            text = _snapshot_text(doc)
            for offset in range(0, len(text), PASSAGE_STRIDE):
                key = (doc_id, offset + 1)
                pairs.setdefault(key, []).append({"document_id": doc_id, "start": offset + 1, "version": side})
                score = _relevance(text[offset:offset + PASSAGE_SIZE], terms) if terms else (0, 0)
                if (not terms or score[0] < 0) and (key not in scores or score < scores[key]):
                    scores[key] = score

    # Rank an aligned pair by its best side, so a new term does not bury the prior passage.
    results: list[Locator] = []
    for key in sorted(scores, key=lambda key: (*scores[key], *key)):
        pair = pairs[key]
        if len(results) + len(pair) <= MAX_SEARCH_RESULTS:
            results.extend(pair)
        if len(results) == MAX_SEARCH_RESULTS:
            break
    return results


@dataclass(frozen=True)
class Evidence:
    tenant_id: int
    sources: dict[int, Source]
    comparison: Comparison | None = None

    def ref(self, task_id: str, locator: Locator) -> str:
        doc_id = locator["document_id"]
        version = locator.get("version") or self.sources[doc_id].version
        return hashlib.sha256(f"{task_id}:{doc_id}:{version}:{locator['start']}".encode()).hexdigest()

    def _observed_document(self, locator: Locator) -> SnapshotDocument:
        assert self.comparison is not None
        return next(doc for doc in self.comparison[locator["version"]] if doc["document_id"] == locator["document_id"])

    def describe(self, locator: Locator) -> dict:
        if "version" in locator:
            return {"name": self._observed_document(locator)["original_name"], "version": locator["version"]}
        return {"name": self.sources[locator["document_id"]].name}

    def search(self, query: str) -> list[Locator]:
        if self.comparison is not None:
            return _search_snapshot(self.comparison, query)
        return _search_passages(self.tenant_id, self.sources, query)

    def read(self, issued: dict[str, Locator]) -> dict[str, str]:
        if self.comparison is None:
            return _read_passages(self.tenant_id, issued)
        passages = {}
        for ref, locator in issued.items():
            start = locator["start"] - 1
            text = _snapshot_text(self._observed_document(locator))[start:start + PASSAGE_SIZE]
            if text:
                passages[ref] = text
        return passages

    def comparison_quotes_are_unchanged(self, citations: list[dict]) -> bool:
        comparison = self.comparison
        if comparison is None or "before" not in comparison:
            return False
        for item in citations:
            other = "after" if item["version"] == "before" else "before"
            if not any(
                doc["document_id"] == item["document_id"]
                and any(item["quote"] in value for _, value, _ in _snapshot_segments(doc))
                for doc in comparison[other]
            ):
                return False
        return True

    def citable_sections(self, issued: dict[str, Locator]) -> dict[str, dict[str, str]]:
        if self.comparison is None:
            return {ref: {"Document text": text} for ref, text in self.read(issued).items()}
        passages = {}
        for ref, locator in issued.items():
            start = locator["start"] - 1
            end = start + PASSAGE_SIZE
            offset = 0
            sections = {}
            for label, value, separator in _snapshot_segments(self._observed_document(locator)):
                value_start = offset + len(label)
                value_end = value_start + len(value)
                if value_start < end and start < value_end:
                    sections[label.rstrip(": \n")] = value[max(0, start - value_start):end - value_start]
                offset = value_end + len(separator)
                if offset >= end:
                    break
            passages[ref] = sections
        return passages
