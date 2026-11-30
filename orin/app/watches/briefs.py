from datetime import datetime

from sqlalchemy import func, select

from ..extensions import db
from .models import BriefAction, BriefMode, Watch, WatchRun


def proposal_mode(watch: Watch | None, run: WatchRun | None) -> BriefMode:
    if watch is None or run is None or watch.revoked_at is not None or run.brief_base_revision is None:
        return BriefMode.NONE
    if watch.trigger["kind"] == "meeting":
        return BriefMode.STANDING if watch.brief_mode == BriefMode.STANDING else BriefMode.NONE
    if watch.brief_mode == BriefMode.PROPOSE:
        return BriefMode.PROPOSE
    if watch.brief_mode == BriefMode.STANDING and watch.trigger["kind"] == "on_change":
        return BriefMode.STANDING
    return BriefMode.NONE


def latest_revision(watch_id: int) -> int:
    return db.session.scalar(select(func.max(BriefAction.revision)).join(
        WatchRun, WatchRun.id == BriefAction.run_id,
    ).where(WatchRun.watch_id == watch_id)) or 0


def apply_replacement(
    run: WatchRun, action: BriefAction, authority: str, *, accepted_at: datetime | None = None,
) -> bool:
    """The caller holds the watch lock and has verified current evidence."""
    revision = latest_revision(run.watch_id)
    if run.brief_base_revision != revision:
        return False
    action.revision = revision + 1
    action.authority = authority
    action.applied_at = accepted_at if accepted_at is not None else func.clock_timestamp()
    return True


def action_view(run: WatchRun, action: BriefAction, latest: int, readable: bool) -> dict:
    if not readable:
        state = "unavailable"
    elif action.revision is not None:
        state = "applied"
    elif run.superseded or run.brief_base_revision != latest:
        state = "stale"
    else:
        state = "pending"
    return {
        "state": state, "revision": action.revision, "authority": action.authority,
        "current": state == "applied" and action.revision == latest,
    }
