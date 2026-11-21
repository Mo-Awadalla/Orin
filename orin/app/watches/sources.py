import json
from dataclasses import dataclass
from datetime import date
from enum import Enum

from sqlalchemy import func, literal_column, select

from ..extensions import db
from ..models import Document, DocumentStatus, ScanStatus, User


MAX_SOURCE_DOCUMENTS = 16
MAX_SNAPSHOT_BYTES = 32_768
Snapshot = list[dict[str, str | int | None]]
_REVISION = literal_column("documents.xmin::text")
_SOURCE_FIELDS = (
    Document.original_name, Document.extracted_text, Document.review_notes, Document.document_type,
    Document.vendor, Document.effective_date, Document.expiration_date, Document.renewal_date,
    Document.review_date, Document.termination_date, Document.retention_category, Document.execution_status,
    Document.review_status,
)


@dataclass(frozen=True)
class Sources:
    snapshot: Snapshot
    revisions: tuple[str, ...]


def owner_is_active(owner_id: int, tenant_id: int) -> bool:
    return db.session.scalar(
        select(User.id).where(User.id == owner_id, User.tenant_id == tenant_id, User.is_active.is_(True))
        .with_for_update(read=True)
    ) is not None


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


def source_revisions(tenant_id: int, document_ids: list[int]) -> tuple[str, ...] | None:
    rows = db.session.execute(_selected(tenant_id, document_ids, _REVISION)).all()
    if [row[0] for row in rows] != document_ids:
        return None
    return tuple(row[1] for row in rows)


def _source_value(value: str | date | Enum | None) -> str | None:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


def read_sources(tenant_id: int, document_ids: list[int]) -> Sources | None:
    query = _selected(tenant_id, document_ids, _REVISION, *_SOURCE_FIELDS).where(
        Document.status == DocumentStatus.COMPLETED,
        Document.scan_status == ScanStatus.CLEAN,
        func.octet_length(Document.extracted_text)
        + func.coalesce(func.octet_length(Document.review_notes), 0) <= MAX_SNAPSHOT_BYTES,
    )
    rows = db.session.execute(query).all()
    if [row[0] for row in rows] != document_ids:
        return None
    snapshot: Snapshot = []
    for document_id, _, *values in rows:
        doc = {column.key: _source_value(value) for column, value in zip(_SOURCE_FIELDS, values, strict=True)}
        if not doc["extracted_text"].strip():
            return None
        snapshot.append({"document_id": document_id, **doc})
    serialized = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        return None
    return Sources(snapshot, tuple(row[1] for row in rows))
