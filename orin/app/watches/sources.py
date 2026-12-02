import hashlib
import json
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Literal, NotRequired, TypedDict, cast

from sqlalchemy import func, inspect, select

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


class CoverageStatus(TypedDict):
    kind: Literal["complete", "size_limit", "access_unavailable"]


class UnreadableSources(TypedDict):
    kind: Literal["unreadable"]
    document_ids: list[int]


Coverage = CoverageStatus | UnreadableSources


@dataclass(frozen=True)
class AuthorizedSources:
    snapshot: Snapshot | None
    revisions: dict[str, int]
    access_revisions: dict[str, int]
    coverage: Coverage


class Comparison(TypedDict):
    after: Snapshot
    before: NotRequired[Snapshot]


_SOURCE_FIELDS = (
    Document.original_name, Document.extracted_text, Document.review_notes, Document.document_type,
    Document.vendor, Document.effective_date, Document.expiration_date, Document.renewal_date,
    Document.review_date, Document.termination_date, Document.retention_category, Document.execution_status,
    Document.review_status,
)

_WATCH_REVISION_FIELDS = (Document.tenant_id, Document.status, Document.scan_status, *_SOURCE_FIELDS)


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


def lock_source_access_revisions(tenant_id: int, document_ids: list[int]) -> dict[str, int] | None:
    rows = db.session.execute(_selected(tenant_id, document_ids, Document.watch_access_revision)).all()
    if [document_id for document_id, _ in rows] != document_ids:
        return None
    return {str(document_id): revision for document_id, revision in rows}


def snapshot_versions(snapshot: Snapshot) -> dict[str, str]:
    # The "watch:" prefix prevents an orphaned watch task from using direct evidence.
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


def lock_authorized_sources(tenant_id: int, document_ids: list[int]) -> AuthorizedSources | None:
    byte_length = (
        func.octet_length if db.session.get_bind().dialect.name == "postgresql" else func.length
    )
    content_bytes = (
        byte_length(Document.extracted_text)
        + func.coalesce(byte_length(Document.review_notes), 0)
    )
    rows = db.session.execute(_selected(
        tenant_id, document_ids, Document.watch_revision, Document.watch_access_revision,
        Document.status, Document.scan_status, content_bytes,
    )).all()
    if [row[0] for row in rows] != document_ids:
        return None
    revisions = {str(document_id): revision for document_id, revision, *_ in rows}
    access_revisions = {str(document_id): access_revision for document_id, _, access_revision, *_ in rows}
    unreadable = [
        document_id for document_id, _, _, status, scan_status, size in rows
        if status != DocumentStatus.COMPLETED or scan_status != ScanStatus.CLEAN or not size
    ]
    if unreadable:
        return AuthorizedSources(None, revisions, access_revisions, {"kind": "unreadable", "document_ids": unreadable})
    if sum(row[5] for row in rows) > MAX_SNAPSHOT_BYTES:
        return AuthorizedSources(None, revisions, access_revisions, {"kind": "size_limit"})

    rows = db.session.execute(_selected(tenant_id, document_ids, *_SOURCE_FIELDS)).all()
    snapshot: Snapshot = []
    for document_id, *values in rows:
        doc = {column.key: _source_value(value) for column, value in zip(_SOURCE_FIELDS, values, strict=True)}
        if not doc["extracted_text"].strip():
            unreadable.append(document_id)
            continue
        snapshot.append(cast(SnapshotDocument, {"document_id": document_id, **doc}))
    if unreadable:
        return AuthorizedSources(None, revisions, access_revisions, {"kind": "unreadable", "document_ids": unreadable})
    serialized = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        return AuthorizedSources(None, revisions, access_revisions, {"kind": "size_limit"})
    return AuthorizedSources(snapshot, revisions, access_revisions, {"kind": "complete"})


def install_watch_revision_trigger(engine) -> None:
    if engine.dialect.name != "postgresql":
        return
    inspector = inspect(engine)
    if not inspector.has_table("documents"):
        return
    columns = {column["name"] for column in inspector.get_columns("documents")}
    if not {"watch_revision", "watch_access_revision"} <= columns:
        return

    watched_columns = ", ".join(column.name for column in _WATCH_REVISION_FIELDS)
    new_values = ", ".join(f"NEW.{column.name}" for column in _WATCH_REVISION_FIELDS)
    old_values = ", ".join(f"OLD.{column.name}" for column in _WATCH_REVISION_FIELDS)
    with engine.begin() as connection:
        connection.exec_driver_sql("""
            CREATE OR REPLACE FUNCTION increment_watch_revision() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                NEW.watch_revision := OLD.watch_revision + 1;
                IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
                    NEW.watch_access_revision := NEW.watch_revision;
                END IF;
                RETURN NEW;
            END;
            $$
        """)
        connection.exec_driver_sql("DROP TRIGGER IF EXISTS documents_watch_revision ON documents")
        connection.exec_driver_sql(f"""
            CREATE TRIGGER documents_watch_revision BEFORE UPDATE OF {watched_columns} ON documents
            FOR EACH ROW WHEN (ROW({new_values}) IS DISTINCT FROM ROW({old_values}))
            EXECUTE FUNCTION increment_watch_revision()
        """)
