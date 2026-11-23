from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from sqlalchemy import and_, func, or_, select

from ..extensions import db
from .evidence import Evidence, lock_sources, versions
from .models import AgentTask, BlockReason, State
from .provider import REQUEST_SECONDS

if TYPE_CHECKING:
    from ..watches.models import Watch, WatchRun


LEASE_SECONDS = REQUEST_SECONDS + 20


@dataclass(frozen=True)
class Lease:
    task_id: str
    token: str


@dataclass(frozen=True)
class TaskScope:
    task: AgentTask
    run: WatchRun | None = None
    watch: Watch | None = None


def enqueue_task(owner_id: int, tenant_id: int, goal: str, source_versions: dict[str, str]) -> AgentTask:
    task = AgentTask(
        id=uuid4().hex, owner_id=owner_id, tenant_id=tenant_id, goal=goal,
        source_versions=source_versions, state=State.QUEUED, turns=[], steps=[],
    )
    db.session.add(task)
    return task


def lock_task(task_id: str, *conditions) -> TaskScope | None:
    from ..watches.models import Watch, WatchRun

    # The run link is immutable. Read it first and take the watch lock before reading its snapshot.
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


def block_task(scope: TaskScope, reason: BlockReason = BlockReason.ACCESS_CHANGED) -> None:
    scope.task.block(reason)
    if scope.run is not None:
        scope.run.comparison = None


def _check_evidence(scope: TaskScope) -> Evidence | Literal[BlockReason.SUPERSEDED] | None:
    """Check access and freshness with the active owner's row locked."""
    task, run, watch = scope.task, scope.run, scope.watch
    if task.state == State.BLOCKED:
        return None
    if run is None:
        sources = lock_sources(task.tenant_id, [int(doc_id) for doc_id in task.source_versions])
        if versions(sources) == task.source_versions:
            return Evidence(task.tenant_id, sources)
    elif (
        watch is not None and run.watch_id == watch.id and run.task_id == task.id and watch.revoked_at is None
        and watch.owner_id == task.owner_id and watch.tenant_id == task.tenant_id
        and set(map(str, watch.source_document_ids)) == task.source_versions.keys()
        and (comparison := run.comparison) is not None
        and comparison.keys() == ({"before", "after"} if watch.trigger["kind"] == "on_change" else {"after"})
        and ("before" not in comparison
             or [doc["document_id"] for doc in comparison["before"]] == watch.source_document_ids)
    ):
        from ..watches.sources import read_sources, snapshot_versions, sources_are_authorized

        ids = watch.source_document_ids
        if snapshot_versions(comparison["after"]) == task.source_versions and sources_are_authorized(task.tenant_id, ids):
            if read_sources(task.tenant_id, ids) == comparison["after"]:
                return Evidence(task.tenant_id, {}, comparison)
            if task.state in (State.QUEUED, State.RUNNING):
                block_task(scope, BlockReason.SUPERSEDED)
            return BlockReason.SUPERSEDED
    block_task(scope)
    return None


def verified_evidence(scope: TaskScope) -> Evidence | None:
    checked = _check_evidence(scope)
    return checked if isinstance(checked, Evidence) else None


def task_view(scope: TaskScope) -> dict:
    checked = _check_evidence(scope)
    view = scope.task.view()
    if scope.run is not None:
        view["superseded"] = checked is BlockReason.SUPERSEDED or scope.task.outcome == BlockReason.SUPERSEDED
    return view


def renew_lease(task: AgentTask) -> None:
    now = db.session.scalar(select(func.clock_timestamp()))
    task.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)


def claim() -> Lease | None:
    with db.session.begin():
        task = db.session.scalar(select(AgentTask).where(or_(
            AgentTask.state == State.QUEUED,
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
