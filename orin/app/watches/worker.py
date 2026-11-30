import math
import time

import click
from flask.cli import AppGroup
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from ..agent.evidence import lock_owner_state
from ..agent.models import AgentTask, State
from ..agent.tasks import (
    enqueue_task,
    expire_meeting,
    lock_watch_tasks,
    reconcile_watch_access,
    scrub_owner_access,
    supersede_observation,
)
from ..extensions import db
from .briefs import latest_revision
from .models import BriefMode, Outcome, ReportMode, Watch, WatchRun
from .resolutions import discard_expired_resolutions
from .schedule import FAILURE_DELAY, meeting_prepare_at, meeting_start, next_due
from .sources import Comparison, lock_authorized_sources, snapshot_versions

watches_cli = AppGroup("watches")


def _queue_observation(
    watch: Watch, run: WatchRun, comparison: Comparison, versions: dict[str, str], source_revisions: dict[str, int],
) -> None:
    task = enqueue_task(watch.owner_id, watch.tenant_id, watch.instruction, versions)
    if watch.brief_mode != BriefMode.NONE:
        run.brief_base_revision = latest_revision(watch.id)
    if watch.weekly_retry_slot is not None:
        task.weekly_retry_at = watch.next_due_at
    db.session.flush()
    run.outcome, run.task_id, run.comparison, run.source_revisions = (
        Outcome.OBSERVED, task.id, comparison, source_revisions,
    )
    db.session.add(run)
    db.session.flush()


def _observe_watch(watch: Watch) -> None:
    kind = watch.trigger["kind"]
    tracks_changes = kind in ("on_change", "meeting")
    prepare_at = meeting_prepare_at(watch.trigger) if kind == "meeting" else None
    if (
        prepare_at is not None and watch.next_due_at < prepare_at
        and db.session.scalar(select(func.clock_timestamp())) < prepare_at
    ):
        watch.next_due_at = prepare_at
        return
    pending = db.session.get(WatchRun, watch.pending_run_id) if watch.pending_run_id is not None else None
    pending_task = None
    tasks = None
    enrolled = watch.meeting_enrollment_id is not None
    if enrolled:
        tasks = lock_watch_tasks(watch.id)
        if pending is not None:
            pending_task = tasks.get(pending.task_id)
    elif kind == "meeting" and pending is not None:
        pending_task = db.session.scalar(select(AgentTask).where(
            AgentTask.id == pending.task_id,
        ).with_for_update().execution_options(populate_existing=True))
    sources = lock_authorized_sources(watch.tenant_id, watch.source_document_ids)
    if not reconcile_watch_access(watch, sources, tasks) and enrolled:
        return
    if watch.pending_run_id is None:
        pending = pending_task = None
    observed_at = db.session.scalar(select(func.clock_timestamp()))
    deadline = meeting_start(watch.trigger) if kind == "meeting" else None
    if deadline is not None and observed_at >= deadline:
        expire_meeting(watch, pending, pending_task)
        return
    if prepare_at is not None and observed_at < prepare_at:
        watch.next_due_at = prepare_at
        return
    snapshot = sources.snapshot if sources is not None else None
    change = kind == "on_change"
    prior = watch.prior_snapshot
    if prior is not None and [doc["document_id"] for doc in prior] != watch.source_document_ids:
        prior = watch.prior_snapshot = None
    watch.coverage = sources.coverage if sources is not None else {"kind": "access_unavailable"}
    if snapshot is not None:
        watch.last_full_coverage_at = observed_at
        if watch.report_mode == ReportMode.OPEN_ITEMS:
            discard_expired_resolutions(watch.id, sources.revisions)
    retry_slot = watch.weekly_retry_slot
    scheduled_for = retry_slot if retry_slot is not None else watch.next_due_at
    if prepare_at is not None and watch.last_outcome is None:
        scheduled_for = prepare_at
    assert scheduled_for is not None
    run = WatchRun(watch_id=watch.id, scheduled_for=scheduled_for, finished_at=observed_at)

    if snapshot is None:
        if kind == "meeting" and pending is not None:
            supersede_observation(pending, pending_task)
            watch.pending_run_id = None
        outcome = Outcome.INCOMPLETE
    elif tracks_changes and (snapshot == prior or (change and prior is None)):
        if pending is not None:
            supersede_observation(pending, pending_task)
            watch.pending_run_id = None
        outcome = Outcome.BASELINE if prior is None else Outcome.UNCHANGED
        watch.prior_snapshot = snapshot
    else:
        versions = snapshot_versions(snapshot)
        if pending is not None and pending_task is None:
            pending_task = db.session.get(AgentTask, pending.task_id)
        if (
            pending_task is not None and pending.source_revisions == sources.revisions
            and pending_task.source_versions == versions
        ):
            outcome = Outcome.FAILED if pending_task.state == State.FAILED else Outcome.UNCHANGED
        else:
            if kind == "meeting" and pending is not None:
                supersede_observation(pending, pending_task)
            comparison: Comparison = {"after": snapshot}
            if tracks_changes and prior is not None:
                comparison["before"] = prior
            _queue_observation(watch, run, comparison, versions, sources.revisions)
            if tracks_changes:
                watch.pending_run_id = run.id
            outcome = Outcome.OBSERVED

    retry_weekly = kind == "weekly" and snapshot is None and retry_slot is None
    if outcome == Outcome.BASELINE or (
        outcome == Outcome.INCOMPLETE and not retry_weekly
        and (not tracks_changes or watch.last_outcome != Outcome.INCOMPLETE)
    ):
        run.outcome = outcome
        db.session.add(run)
    watch.weekly_retry_slot = scheduled_for if retry_weekly else None
    watch.last_checked_at = observed_at
    watch.last_outcome = outcome
    if snapshot is None and (tracks_changes or retry_weekly):
        due = observed_at + FAILURE_DELAY
        watch.next_due_at = min(due, deadline) if deadline is not None else due
    else:
        watch.next_due_at = next_due(watch.trigger, observed_at)


def _work_once() -> bool:
    cursor = None
    while True:
        with db.session.begin():
            due = select(
                Watch.id, Watch.owner_id, Watch.tenant_id, Watch.next_due_at,
            ).where(Watch.revoked_at.is_(None), Watch.next_due_at <= func.clock_timestamp())
            if cursor is not None:
                due = due.where(or_(
                    Watch.next_due_at > cursor[0],
                    and_(Watch.next_due_at == cursor[0], Watch.id > cursor[1]),
                ))
            candidate = db.session.execute(due.order_by(Watch.next_due_at, Watch.id).limit(1)).first()
            if candidate is None:
                return False
            watch_id, owner_id, tenant_id, scheduled_for = candidate

            try:
                with db.session.begin_nested():
                    owner_active = lock_owner_state(owner_id, tenant_id, nowait=True)
            except OperationalError as error:
                if getattr(error.orig, "pgcode", None) != "55P03":
                    raise
                cursor = (scheduled_for, watch_id)
                continue

            if owner_active is not True:
                if owner_active is None:
                    lock_owner_state(owner_id, tenant_id, exclusive=True)
                scrub_owner_access(owner_id, tenant_id)
                return True

            watch = db.session.scalar(select(Watch).where(
                Watch.id == watch_id, Watch.revoked_at.is_(None),
                Watch.next_due_at == scheduled_for,
            ).with_for_update(skip_locked=True).execution_options(populate_existing=True))
            if watch is None:
                cursor = (scheduled_for, watch_id)
                continue
            _observe_watch(watch)
            return True


@watches_cli.command("work")
@click.option("--poll-seconds", default=5, show_default=True, type=click.FloatRange(0.1, 60))
def work(poll_seconds: float):
    if not math.isfinite(poll_seconds):
        raise click.BadParameter("Must be a finite number.", param_hint="--poll-seconds")
    if db.engine.dialect.name != "postgresql":
        raise click.ClickException("The watch worker requires PostgreSQL.")
    while True:
        try:
            if _work_once():
                continue
        except SQLAlchemyError:
            click.echo("Watch database operation failed; retrying.", err=True)
        finally:
            db.session.remove()
        time.sleep(poll_seconds)
