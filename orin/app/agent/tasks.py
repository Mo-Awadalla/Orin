from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import and_, delete, func, or_, select

from ..extensions import db
from ..matters.models import Matter, MatterGrant
from .evidence import Evidence, lock_owner, lock_sources, versions
from .models import AgentTask, BlockReason, State
from .provider import REQUEST_SECONDS

if TYPE_CHECKING:
    from ..watches.models import Watch, WatchRun
    from ..watches.sources import AuthorizedSources


LEASE_SECONDS = REQUEST_SECONDS + 20
_ACTIVE_STATES = (State.QUEUED, State.RUNNING, State.WAITING)


@dataclass(frozen=True)
class Lease:
    task_id: str
    token: str


@dataclass(frozen=True)
class TaskScope:
    task: AgentTask
    run: WatchRun | None = None
    watch: Watch | None = None
    watch_tasks: dict[str, AgentTask] | None = None


def enqueue_task(owner_id: int, tenant_id: int, goal: str, source_versions: dict[str, str]) -> AgentTask:
    task = AgentTask(
        id=uuid4().hex, owner_id=owner_id, tenant_id=tenant_id, goal=goal,
        source_versions=source_versions, state=State.QUEUED, turns=[], steps=[],
    )
    db.session.add(task)
    return task


def lock_task(task_id: str, *conditions) -> TaskScope | None:
    from ..watches.models import Watch, WatchRun

    identity = db.session.execute(select(AgentTask.owner_id, AgentTask.tenant_id).where(
        AgentTask.id == task_id, *conditions,
    )).one_or_none()
    if identity is None or not lock_owner(*identity):
        return None
    watch_id = db.session.scalar(select(WatchRun.watch_id).where(WatchRun.task_id == task_id))
    watch = None
    if watch_id is not None:
        watch = db.session.scalar(
            select(Watch).where(Watch.id == watch_id).with_for_update().execution_options(populate_existing=True)
        )
    task = db.session.scalar(select(AgentTask).where(
        AgentTask.id == task_id, *conditions,
    ).with_for_update().execution_options(populate_existing=True))
    if task is None:
        return None
    run = None
    if watch is not None:
        run = db.session.scalar(
            select(WatchRun).where(WatchRun.task_id == task_id).execution_options(populate_existing=True)
        )
    return TaskScope(task, run, watch)


def lock_watch_tasks(watch_id: int) -> dict[str, AgentTask]:
    from ..watches.models import WatchRun

    tasks = db.session.scalars(
        select(AgentTask).join(WatchRun, WatchRun.task_id == AgentTask.id).where(WatchRun.watch_id == watch_id)
        .order_by(AgentTask.id).with_for_update(of=AgentTask).execution_options(populate_existing=True)
    )
    return {task.id: task for task in tasks}


def scrub_watch(watch: Watch, tasks: dict[str, AgentTask] | None = None) -> None:
    from ..watches.models import Outcome, ReportMode, WatchResolution, WatchRun

    watch.coverage = None
    watch.last_full_coverage_at = None
    if watch.report_mode == ReportMode.OPEN_ITEMS:
        db.session.execute(delete(WatchResolution).where(WatchResolution.watch_id == watch.id))

    has_history = db.session.scalar(select(WatchRun.id).where(
        WatchRun.watch_id == watch.id,
        or_(WatchRun.comparison.is_not(None), WatchRun.report.is_not(None), WatchRun.citations.is_not(None)),
    ).limit(1))
    if (
        watch.prior_snapshot is None and watch.pending_run_id is None and has_history is None
    ):
        return
    if tasks is None:
        tasks = lock_watch_tasks(watch.id)

    watch.prior_snapshot = None
    watch.pending_run_id = None
    runs = db.session.scalars(select(WatchRun).where(WatchRun.watch_id == watch.id)).all()
    for run in runs:
        run.superseded = True
        run.comparison = None
        if run.task_id is not None:
            block_task(TaskScope(tasks[run.task_id], run, watch))
        elif run.outcome in (Outcome.REPORT, Outcome.QUESTION):
            run.outcome, run.report, run.citations = Outcome.INCOMPLETE, None, None


def reconcile_watch_access(
    watch: Watch, sources: AuthorizedSources | None, tasks: dict[str, AgentTask] | None = None,
) -> bool:
    """For enrolled watches, pass every linked task already locked."""
    if watch.meeting_enrollment_id is not None:
        from ..watches.models import MeetingEnrollment

        assert tasks is not None
        pinned_revisions = db.session.scalar(
            select(Matter.source_access_revisions)
            .select_from(MeetingEnrollment)
            .join(MatterGrant, MatterGrant.id == MeetingEnrollment.grant_id)
            .join(Matter, Matter.id == MeetingEnrollment.matter_id)
            .where(
                MeetingEnrollment.id == watch.meeting_enrollment_id,
                MeetingEnrollment.owner_id == watch.owner_id,
                MeetingEnrollment.tenant_id == watch.tenant_id,
                MeetingEnrollment.revoked_at.is_(None),
                Matter.tenant_id == watch.tenant_id,
                MatterGrant.matter_id == Matter.id,
                MatterGrant.user_id == watch.owner_id,
                MatterGrant.revoked_at.is_(None),
            )
            .with_for_update(read=True, of=MatterGrant)
        )
        if sources is None or pinned_revisions != sources.access_revisions:
            watch.next_due_at = None
            sources = None
    if sources is None:
        scrub_watch(watch, tasks)
        watch.coverage = {"kind": "access_unavailable"}
        return False
    if watch.source_access_revisions != sources.access_revisions:
        had_access = watch.source_access_revisions is not None
        scrub_watch(watch, tasks)
        if had_access:
            watch.coverage = {"kind": "access_unavailable"}
        watch.source_access_revisions = sources.access_revisions
    return True


def scrub_owner_access(owner_id: int, tenant_id: int) -> None:
    from ..watches.models import Watch, WatchRun
    from ..watches.schedule import FAILURE_DELAY, meeting_prepare_at, meeting_start, next_due

    watches = db.session.scalars(
        select(Watch).where(
            Watch.owner_id == owner_id, Watch.tenant_id == tenant_id,
        ).order_by(Watch.id).with_for_update()
    ).all()
    now = datetime.now(timezone.utc)
    for watch in watches:
        scrub_watch(watch)
        watch.weekly_retry_slot = None
        watch.last_checked_at = now
        watch.coverage = {"kind": "access_unavailable"}
        if watch.meeting_enrollment_id is not None:
            watch.next_due_at = None
        elif watch.trigger["kind"] == "meeting":
            if watch.revoked_at is None and watch.next_due_at is not None:
                checked_at = db.session.scalar(select(func.clock_timestamp()))
                starts = meeting_start(watch.trigger)
                prepare_at = meeting_prepare_at(watch.trigger)
                if checked_at < prepare_at:
                    watch.next_due_at = prepare_at
                else:
                    watch.next_due_at = min(checked_at + FAILURE_DELAY, starts) if checked_at < starts else None
        else:
            watch.next_due_at = now + FAILURE_DELAY if watch.trigger["kind"] == "on_change" else next_due(
                watch.trigger, now,
            )

    linked_ids = select(WatchRun.task_id).join(Watch, Watch.id == WatchRun.watch_id).where(
        Watch.owner_id == owner_id, Watch.tenant_id == tenant_id, WatchRun.task_id.is_not(None),
    )
    direct_tasks = db.session.scalars(select(AgentTask).where(
        AgentTask.owner_id == owner_id, AgentTask.tenant_id == tenant_id, AgentTask.id.not_in(linked_ids),
    ).order_by(AgentTask.id).with_for_update())
    for task in direct_tasks:
        block_task(TaskScope(task))


def block_task(scope: TaskScope, reason: BlockReason = BlockReason.ACCESS_CHANGED) -> None:
    scope.task.block(reason)
    if scope.run is not None:
        scope.run.superseded = True
        scope.run.comparison = None


def supersede_observation(run: WatchRun, task: AgentTask | None = None) -> None:
    run.superseded = True
    if task is not None and task.state in _ACTIVE_STATES:
        block_task(TaskScope(task, run), BlockReason.SUPERSEDED)


def expire_meeting(watch: Watch, run: WatchRun | None, task: AgentTask | None) -> None:
    if watch.pending_run_id is None or (run is not None and watch.pending_run_id == run.id):
        watch.pending_run_id = None
        watch.next_due_at = None
    if task is not None and task.state in _ACTIVE_STATES:
        block_task(TaskScope(task, run, watch), BlockReason.MEETING_STARTED)


def meeting_work_at(scope: TaskScope) -> datetime | None:
    """Check the wall clock with owner, watch, task and source locks held."""
    from ..watches.schedule import meeting_start

    watch = scope.watch
    assert watch is not None and watch.trigger["kind"] == "meeting"
    checked_at = db.session.scalar(select(func.clock_timestamp()))
    if checked_at >= meeting_start(watch.trigger):
        expire_meeting(watch, scope.run, scope.task)
        return None
    return checked_at


def verified_evidence(scope: TaskScope, sources: AuthorizedSources | None = None) -> Evidence | None:
    """Require the caller to hold the active owner's row lock."""
    task, run, watch = scope.task, scope.run, scope.watch
    if task.state == State.BLOCKED:
        return None
    if run is None:
        direct_sources = lock_sources(task.tenant_id, [int(doc_id) for doc_id in task.source_versions])
        if versions(direct_sources) == task.source_versions:
            return Evidence(task.tenant_id, direct_sources)
    elif (
        watch is not None and run.watch_id == watch.id and run.task_id == task.id and watch.revoked_at is None
        and watch.owner_id == task.owner_id and watch.tenant_id == task.tenant_id
        and set(map(str, watch.source_document_ids)) == task.source_versions.keys()
        and (comparison := run.comparison) is not None
        and (
            watch.trigger["kind"] == "meeting" and comparison.keys() in ({"after"}, {"before", "after"})
            or comparison.keys() == ({"before", "after"} if watch.trigger["kind"] == "on_change" else {"after"})
        )
        and ("before" not in comparison
             or [doc["document_id"] for doc in comparison["before"]] == watch.source_document_ids)
    ):
        from ..watches.sources import lock_authorized_sources, snapshot_versions

        tasks = scope.watch_tasks
        if tasks is None and watch.meeting_enrollment_id is not None:
            tasks = lock_watch_tasks(watch.id)
        sources = sources or lock_authorized_sources(task.tenant_id, watch.source_document_ids)
        if not reconcile_watch_access(watch, sources, tasks) or task.state == State.BLOCKED:
            return None
        kind = watch.trigger["kind"]
        if kind == "meeting" and task.state in _ACTIVE_STATES and meeting_work_at(scope) is None:
            return None
        current_occurrence = (
            kind == "weekly" or task.state == State.COMPLETED or watch.pending_run_id == run.id
        )
        current = (
            sources.snapshot is not None
            and sources.snapshot == comparison["after"]
            and sources.revisions == run.source_revisions
            and snapshot_versions(comparison["after"]) == task.source_versions
        )
        if current_occurrence and not run.superseded and current:
            return Evidence(task.tenant_id, {}, comparison)
        supersede_observation(run, task if kind == "meeting" or task.state != State.WAITING else None)
        return None
    block_task(scope)
    return None


def task_view(scope: TaskScope, sources: AuthorizedSources | None = None) -> dict:
    verified_evidence(scope, sources)
    view = scope.task.view()
    if scope.run is not None:
        view["superseded"] = scope.run.superseded and scope.task.outcome != BlockReason.ACCESS_CHANGED
    return view


def renew_lease(task: AgentTask) -> None:
    now = db.session.scalar(select(func.clock_timestamp()))
    task.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)


def retry_weekly_failure(scope: TaskScope) -> None:
    task, watch = scope.task, scope.watch
    if (
        scope.run is None or watch is None or watch.trigger["kind"] != "weekly"
        or task.weekly_retry_at is not None
    ):
        return
    from ..watches.schedule import FAILURE_DELAY

    task.weekly_retry_at = db.session.scalar(select(func.clock_timestamp())) + FAILURE_DELAY
    task.release(State.QUEUED)


def claim() -> Lease | None:
    with db.session.begin():
        task = db.session.scalar(select(AgentTask).where(or_(
            and_(AgentTask.state == State.QUEUED, or_(
                AgentTask.weekly_retry_at.is_(None), AgentTask.weekly_retry_at <= func.clock_timestamp(),
            )),
            and_(AgentTask.state == State.RUNNING, AgentTask.lease_expires_at <= func.clock_timestamp()),
        )).order_by(AgentTask.created_at, AgentTask.id).limit(1).with_for_update(skip_locked=True))
        if task is None:
            return None
        token = uuid4().hex
        renew_lease(task)
        task.state = State.RUNNING
        task.lease_token = token
        return Lease(task.id, token)


def lock_claim(lease: Lease) -> TaskScope | None:
    return lock_task(
        lease.task_id, AgentTask.state == State.RUNNING, AgentTask.lease_token == lease.token,
        AgentTask.lease_expires_at > func.clock_timestamp(),
    )
