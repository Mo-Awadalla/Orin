"""Job reconciliation, redrive, and operational CLI commands."""
from __future__ import annotations

import enum
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import click
from flask import current_app
from flask.cli import AppGroup
from sqlalchemy import or_, select

from .extensions import db
from .job_ids import rq_job_id
from .models import (
    AuditEvent,
    DocumentJob,
    DocumentJobAttempt,
    DocumentJobStatus,
    DocumentStatus,
)
from .processors.worker import _event, _lock_document, _retire_if_reviewed, _reviewed_result, enqueue_rq

ACTIVE_STATUSES = {
    DocumentJobStatus.PENDING,
    DocumentJobStatus.QUEUED,
    DocumentJobStatus.PROCESSING,
    DocumentJobStatus.RETRY_SCHEDULED,
}
UNCLAIMED_STATUSES = ACTIVE_STATUSES - {DocumentJobStatus.PROCESSING}
DELIVERY_FAILED_MESSAGE = "Document could not be delivered to a worker"


class Broker(enum.Enum):
    """What RQ can still do for a job, read from its record, queue, and execution registry."""

    READY = "ready"            # queued or deferred: a worker will dequeue it
    SCHEDULED = "scheduled"    # a native retry is waiting for its interval
    RUNNING = "running"        # a registered execution; RQ maintenance reclaims it on expiry
    ABSENT = "absent"          # no record: a dispatch is owed
    ENDED = "ended"            # failed, stopped, or canceled without a registered execution
    FINISHED = "finished"      # RQ success cannot establish which SQL attempt finished
    ORPHANED = "orphaned"      # started without a registered execution, or another unowned status
    UNREADABLE = "unreadable"  # Redis failed; nothing is known


LIVE_BROKER = {Broker.READY, Broker.SCHEDULED, Broker.RUNNING}
ENDED_UNCLAIMED_DELIVERY = {Broker.ENDED, Broker.FINISHED}


def utcnow():
    return datetime.now(timezone.utc)


class RedriveScopeMismatch(ValueError):
    pass


def redrive_job(job):
    if job.status != DocumentJobStatus.FAILED:
        raise ValueError("Only failed jobs can be retried")
    # One active job per document. Redrive takes no job-row lock under this
    # document lock, so it cannot deadlock with a worker that locks its job first.
    document = _lock_document(job.document_id)
    if document is None or job.tenant_id != document.tenant_id:
        db.session.rollback()
        raise RedriveScopeMismatch("Job cannot be retried")
    if _reviewed_result(document):
        db.session.rollback()
        raise ValueError("A completed, reviewed document cannot be retried")
    inconsistent = or_(
        DocumentJob.document_id != document.id,
        DocumentJob.tenant_id.is_distinct_from(document.tenant_id),
    )
    active = DocumentJob.query.filter(
        or_(DocumentJob.document_id == document.id, DocumentJob.parent_job_id == job.id),
        DocumentJob.status.in_(ACTIVE_STATUSES),
    ).populate_existing().order_by(inconsistent.desc(), DocumentJob.id.desc()).first()
    if active and (active.document_id, active.tenant_id) != (document.id, document.tenant_id):
        db.session.rollback()
        raise RedriveScopeMismatch("Job cannot be retried")
    if active:
        db.session.rollback()
        return active, False
    child = DocumentJob(
        document_id=job.document_id,
        tenant_id=job.tenant_id,
        backend=job.backend,
        status=DocumentJobStatus.PENDING,
        max_attempts=job.max_attempts,
        correlation_id=job.correlation_id,
        parent_job_id=job.id,
    )
    db.session.add(child)
    db.session.flush()
    child.rq_job_id = rq_job_id(child.id)
    document.status = DocumentStatus.PENDING
    document.error_message = None
    db.session.add(AuditEvent(
        tenant_id=job.tenant_id, document_id=job.document_id, action="job.redrive",
        details={"parent_job_id": job.id, "job_id": child.id},
    ))
    db.session.commit()
    if child.backend == "rq":
        enqueue_rq(child.id)
    return child, True


def _broker_state(connection, rq_id):
    """Classify an RQ record with point reads only; never scan a queue or a registry."""
    from redis.exceptions import RedisError
    from rq.exceptions import NoSuchJobError
    from rq.executions import Execution
    from rq.job import Job, JobStatus
    from rq.registry import StartedJobRegistry

    try:
        rq_job = Job.fetch(rq_id, connection=connection)
        status = rq_job.get_status(refresh=False)
        if status in (JobStatus.QUEUED, JobStatus.DEFERRED):
            return Broker.READY
        if status == JobStatus.SCHEDULED:
            return Broker.SCHEDULED
        if status not in (JobStatus.STARTED, JobStatus.FINISHED, JobStatus.FAILED, JobStatus.STOPPED, JobStatus.CANCELED):
            return Broker.ORPHANED
        started_key = StartedJobRegistry(rq_job.origin, connection=connection).key
        registered = any(
            connection.zscore(started_key, Execution(execution_id.decode(), rq_id, connection).composite_key)
            is not None for execution_id in connection.zrange(rq_job.execution_registry.key, 0, -1)
        )
    except NoSuchJobError:
        return Broker.ABSENT
    except RedisError as exc:
        _event("job_broker_unreadable", rq_job_id=rq_id, error_type=exc.__class__.__name__)
        return Broker.UNREADABLE
    if registered:
        return Broker.RUNNING
    if status == JobStatus.FINISHED:
        return Broker.FINISHED
    return Broker.ORPHANED if status == JobStatus.STARTED else Broker.ENDED


def _lock_in(job_id, statuses):
    """Lock the row if it is still in `statuses`; an unclaimed row must also carry no lease."""
    job = DocumentJob.query.filter_by(id=job_id).populate_existing().with_for_update().one_or_none()
    if job is not None and job.status in statuses and (
        job.status == DocumentJobStatus.PROCESSING or job.lease_token is None
    ):
        return job
    db.session.rollback()
    return None


def _comparable(moment, stored):
    return moment.replace(tzinfo=None) if stored is not None and stored.tzinfo is None else moment


def _document_outcome_after_settlement(job, document, failure: str | None) -> tuple[DocumentStatus, str | None]:
    if document.status not in (DocumentStatus.PENDING, DocumentStatus.PROCESSING):
        return document.status, document.error_message
    # Claims take the same document lock. The sibling states cannot gain an owner before this commit.
    sibling = db.session.scalar(
        select(DocumentJob.status).where(
            DocumentJob.document_id == document.id,
            DocumentJob.id != job.id,
            DocumentJob.status.in_(ACTIVE_STATUSES),
        ).order_by((DocumentJob.status == DocumentJobStatus.PROCESSING).desc()).limit(1)
    )
    if sibling == DocumentJobStatus.PROCESSING:
        return DocumentStatus.PROCESSING, None
    if sibling is not None or failure is None:
        return DocumentStatus.PENDING, None
    return DocumentStatus.FAILED, failure


def _recover_stale_lease(job_id, connection, now, lease_cutoff, counts):
    """Revoke an expired lease only when RQ has no record left to deliver or reclaim it."""
    job = _lock_in(job_id, {DocumentJobStatus.PROCESSING})
    if job is None:
        return
    if job.heartbeat_at is not None and job.heartbeat_at >= _comparable(lease_cutoff, job.heartbeat_at):
        db.session.rollback()
        return
    rq_id = job.rq_job_id or rq_job_id(job.id)
    broker = _broker_state(connection, rq_id) if job.backend == "rq" else Broker.ABSENT
    if broker not in (Broker.ABSENT, Broker.ENDED):
        db.session.rollback()
        _count_unresolved(job_id, rq_id, DocumentJobStatus.PROCESSING, broker, counts)
        return
    document = _lock_document(job.document_id)
    if _retire_if_reviewed(job, document):
        counts["failed"] += 1
        return
    retryable = broker is Broker.ABSENT and job.attempts < job.max_attempts
    attempt = DocumentJobAttempt.query.filter_by(job_id=job.id, attempt_number=job.attempts).first()
    if attempt and attempt.status == "processing":
        attempt.status = "abandoned"
        attempt.finished_at = now
        attempt.retryable = retryable
        attempt.error_code = "worker_lost"
        attempt.error_message = "Worker heartbeat lease expired"
        attempt.termination_reason = "worker_lost"
        elapsed = _comparable(now, attempt.started_at) - attempt.started_at
        attempt.duration_ms = max(0, int(elapsed.total_seconds() * 1000))
    job.heartbeat_at = None
    job.lease_token = None
    if retryable:
        job.status = DocumentJobStatus.PENDING
    else:
        job.status = DocumentJobStatus.FAILED
        job.failure_kind = "worker_lost"
        job.last_error = (
            "Worker heartbeat lease expired after all attempts" if broker is Broker.ABSENT
            else "Worker heartbeat lease expired after delivery ended"
        )
        job.finished_at = now
    status, error = _document_outcome_after_settlement(job, document, None if retryable else job.last_error)
    document.status = status
    document.error_message = error
    db.session.add(AuditEvent(
        tenant_id=job.tenant_id, document_id=job.document_id, action="job.recovered",
        details={"job_id": job_id, "outcome": job.status.value, "reason": "worker_lost"},
    ))
    db.session.commit()
    if not retryable:
        counts["failed"] += 1
    elif enqueue_rq(job_id) is not None:
        counts["requeued"] += 1


def _fail_undelivered(job_id, connection, now):
    """Settle an unclaimed job whose RQ record ended; its delivery budget is spent."""
    job = _lock_in(job_id, UNCLAIMED_STATUSES)
    if job is None:
        return False
    rq_id = job.rq_job_id or rq_job_id(job_id)
    if _broker_state(connection, rq_id) not in ENDED_UNCLAIMED_DELIVERY:
        db.session.rollback()
        return False
    document = _lock_document(job.document_id)
    if _retire_if_reviewed(job, document):
        return True
    document_id, correlation_id = job.document_id, job.correlation_id
    job.status = DocumentJobStatus.FAILED
    job.failure_kind = "delivery_failed"
    job.last_error = DELIVERY_FAILED_MESSAGE
    job.retry_at = None
    job.finished_at = now
    status, error = _document_outcome_after_settlement(job, document, DELIVERY_FAILED_MESSAGE)
    document.status = status
    document.error_message = error
    db.session.add(AuditEvent(
        tenant_id=job.tenant_id, document_id=document_id, action="job.recovered",
        details={"job_id": job_id, "outcome": DocumentJobStatus.FAILED.value, "reason": "delivery_failed"},
    ))
    db.session.commit()
    _event("job_delivery_failed", job_id=job_id, document_id=document_id,
           correlation_id=correlation_id, rq_job_id=rq_id)
    return True


def _release_retry(job_id, attempts, connection, now):
    """Release the scanned retry generation on a broker read taken under the row lock.

    Returns the broker state that authorized the release, or None. A lost retry waits for its own retry_at.
    """
    job = _lock_in(job_id, {DocumentJobStatus.RETRY_SCHEDULED})
    if job is None:
        return None
    broker = _broker_state(connection, job.rq_job_id or rq_job_id(job_id)) if job.attempts == attempts else None
    if broker is Broker.READY:
        job.status = DocumentJobStatus.QUEUED
        job.queued_at = now
    elif broker is Broker.ABSENT and (job.retry_at is None or job.retry_at <= _comparable(now, job.retry_at)):
        job.status = DocumentJobStatus.PENDING
    else:
        db.session.rollback()
        return None
    job.retry_at = None
    db.session.commit()
    return broker


def _count_unresolved(job_id, rq_id, status, broker, counts):
    if broker is Broker.UNREADABLE:
        counts["broker_unavailable"] += 1
    elif broker in (Broker.ORPHANED, Broker.FINISHED):
        counts["orphaned"] += 1
        _event("job_broker_orphaned", job_id=job_id, rq_job_id=rq_id, status=status.value)
    else:
        counts["stale_deferred"] += 1


def reconcile_jobs():
    """Converge durable jobs with RQ: dispatch what RQ lost, settle what RQ ended, leave live work alone."""
    from redis import Redis

    now = utcnow()
    lease_cutoff = now - timedelta(seconds=int(current_app.config["JOB_LEASE_SECONDS"]))
    counts = dict.fromkeys((
        "enqueued", "requeued", "failed", "state_repaired",
        "delivery_failed", "stale_deferred", "orphaned", "broker_unavailable",
    ), 0)
    candidates = db.session.execute(
        select(DocumentJob.id, DocumentJob.status, DocumentJob.backend, DocumentJob.rq_job_id,
               DocumentJob.heartbeat_at, DocumentJob.attempts)
        .where(DocumentJob.status.in_(ACTIVE_STATUSES)).order_by(DocumentJob.id)
    ).all()
    db.session.rollback()
    broker_client = (
        Redis.from_url(current_app.config["REDIS_URL"], socket_connect_timeout=5, socket_timeout=5)
        if any(candidate.backend == "rq" for candidate in candidates) else nullcontext()
    )
    with broker_client as connection:
        for job_id, status, backend, rq_id, heartbeat, attempts in candidates:
            rq_id = rq_id or rq_job_id(job_id)
            if status == DocumentJobStatus.PROCESSING:
                if heartbeat is None or heartbeat < _comparable(lease_cutoff, heartbeat):
                    _recover_stale_lease(job_id, connection, now, lease_cutoff, counts)
                continue
            if backend != "rq":
                continue
            broker = _broker_state(connection, rq_id)
            if broker in ENDED_UNCLAIMED_DELIVERY:
                counts["delivery_failed"] += _fail_undelivered(job_id, connection, now)
            elif status == DocumentJobStatus.RETRY_SCHEDULED and broker in (Broker.READY, Broker.ABSENT):
                released = _release_retry(job_id, attempts, connection, now)
                if released is Broker.READY:
                    counts["state_repaired"] += 1
                elif released is Broker.ABSENT and enqueue_rq(job_id) is not None:
                    counts["requeued"] += 1
            elif status == DocumentJobStatus.PENDING and broker is Broker.READY:
                counts["state_repaired"] += enqueue_rq(job_id) is not None
            elif broker is Broker.ABSENT:
                if enqueue_rq(job_id) is not None:
                    counts["enqueued" if status == DocumentJobStatus.PENDING else "requeued"] += 1
            elif broker not in LIVE_BROKER:
                _count_unresolved(job_id, rq_id, status, broker, counts)
    return counts


jobs_cli = AppGroup("jobs", help="Inspect and recover durable document jobs.")


@jobs_cli.command("retry")
@click.argument("job_id", type=int)
def retry_command(job_id):
    job = db.session.get(DocumentJob, job_id)
    if not job:
        raise click.ClickException("Job not found")
    try:
        child, created = redrive_job(job)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"job_id={child.id} created={str(created).lower()}")


@jobs_cli.command("reconcile")
def reconcile_command():
    counts = reconcile_jobs()
    click.echo(" ".join(f"{key}={value}" for key, value in counts.items()))


@jobs_cli.command("health")
def health_command():
    from .worker import worker_health
    ok, detail = worker_health()
    click.echo(detail)
    if not ok:
        raise click.ClickException(detail)
