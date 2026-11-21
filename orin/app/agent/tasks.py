from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import and_, func, or_, select

from ..extensions import db
from .evidence import Source, lock_sources, versions
from .models import AgentTask, State
from .provider import REQUEST_SECONDS


LEASE_SECONDS = REQUEST_SECONDS + 20


@dataclass(frozen=True)
class Lease:
    task_id: str
    token: str


def lock_task(task_id: str, *conditions) -> AgentTask | None:
    return db.session.scalar(select(AgentTask).where(
        AgentTask.id == task_id, *conditions,
    ).with_for_update().execution_options(populate_existing=True))


def verified_sources(task: AgentTask) -> dict[int, Source] | None:
    if task.state == State.BLOCKED:
        return None
    sources = lock_sources(task.tenant_id, [int(doc_id) for doc_id in task.source_versions])
    if versions(sources) == task.source_versions:
        return sources
    task.block()
    return None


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


def lock_claim(lease: Lease) -> AgentTask | None:
    return lock_task(
        lease.task_id, AgentTask.state == State.RUNNING, AgentTask.lease_token == lease.token,
        AgentTask.lease_expires_at > func.clock_timestamp(),
    )
