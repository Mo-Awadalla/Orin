import hashlib
import json
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import NotRequired, TypedDict, cast

from sqlalchemy import func, select

from ..extensions import db
from ..models import Document, DocumentStatus, ScanStatus


MAX_SOURCE_DOCUMENTS = 16
MAX_SNAPSHOT_BYTES = 32_768


class SnapshotDocument(TypedDict):
    document_id: int
    original_name: str
    extracted_text: str
    review_notes: str | None


Snapshot = list[SnapshotDocument]


@dataclass(frozen=True)
class AuthorizedSources:
    snapshot: Snapshot | None


class Comparison(TypedDict):
    after: Snapshot
    before: NotRequired[Snapshot]


_SOURCE_FIELDS = (
    Document.original_name, Document.extracted_text, Document.review_notes, Document.document_type,
    Document.vendor, Document.effective_date, Document.expiration_date, Document.renewal_date,
    Document.review_date, Document.termination_date, Document.retention_category, Document.execution_status,
    Document.review_status,
)


def _selected(tenant_id: int, document_ids: list[int], *columns):
    return (
        select(Document.id, *columns)
        .where(Document.tenant_id == tenant_id, Document.id.in_(document_ids))
        .order_by(Document.id)
        .with_for_update(read=True)
    )


def sources_are_authorized(tenant_id: int, document_ids: list[int]) -> bool:
    rows = db.session.execute(_selected(tenant_id, document_ids)).scalars().all()
    return list(rows) == document_ids


def snapshot_versions(snapshot: Snapshot) -> dict[str, str]:
    # A linked task that loses its run cannot fall back to direct evidence.
    return {
        str(doc["document_id"]): "watch:" + hashlib.sha256(
            json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        ).hexdigest()
        for doc in snapshot
    }


def _source_value(value: str | date | Enum | None) -> str | None:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


def read_sources(tenant_id: int, document_ids: list[int]) -> Snapshot | None:
    query = _selected(tenant_id, document_ids, *_SOURCE_FIELDS).where(
        Document.status == DocumentStatus.COMPLETED,
        Document.scan_status == ScanStatus.CLEAN,
        func.octet_length(Document.extracted_text)
        + func.coalesce(func.octet_length(Document.review_notes), 0) <= MAX_SNAPSHOT_BYTES,
    )
    rows = db.session.execute(query).all()
    if [row[0] for row in rows] != document_ids:
        return None
    snapshot: Snapshot = []
    for document_id, *values in rows:
        doc = {column.key: _source_value(value) for column, value in zip(_SOURCE_FIELDS, values, strict=True)}
        if not doc["extracted_text"].strip():
            return None
        snapshot.append(cast(SnapshotDocument, {"document_id": document_id, **doc}))
    serialized = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        return None
    return snapshot


def lock_authorized_sources(tenant_id: int, document_ids: list[int]) -> AuthorizedSources | None:
    if not sources_are_authorized(tenant_id, document_ids):
        return None
    return AuthorizedSources(read_sources(tenant_id, document_ids))
