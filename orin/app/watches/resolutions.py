import hashlib
import json

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from ..extensions import db
from .models import WatchResolution, WatchRun


def _revision_digest(revisions: dict[str, int]) -> str:
    return hashlib.sha256(json.dumps(revisions, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def current_resolutions(watch_id: int, revisions: dict[str, int]):
    return select(WatchResolution).where(
        WatchResolution.watch_id == watch_id, WatchResolution.revision_digest == _revision_digest(revisions),
    )


def discard_expired_resolutions(watch_id: int, revisions: dict[str, int]) -> None:
    db.session.execute(delete(WatchResolution).where(
        WatchResolution.watch_id == watch_id, WatchResolution.revision_digest != _revision_digest(revisions),
    ))


def remember_resolution(run: WatchRun, citation: dict) -> None:
    quote = citation["quote"]
    db.session.execute(insert(WatchResolution).values(
        watch_id=run.watch_id, revision_digest=_revision_digest(run.source_revisions),
        document_id=citation["document_id"], quote_digest=hashlib.sha256(quote.encode()).hexdigest(), quote=quote,
    ).on_conflict_do_nothing(constraint="uq_watch_resolution"))
