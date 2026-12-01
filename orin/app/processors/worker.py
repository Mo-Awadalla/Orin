"""Durable document job execution and RQ enqueueing."""
from __future__ import annotations

import json
import logging
import os
import socket
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from flask import current_app
from rq.timeouts import JobTimeoutException
from sqlalchemy import select, update

from orin.config import Config
from orin.intake import DocumentIntake
from orin.storage import get_storage_backend, local_file_for_processing

from ..extensions import db
from ..job_ids import rq_job_id
from ..models import (
    AuditEvent,
    Document,
    DocumentJob,
    DocumentJobAttempt,
    DocumentJobStatus,
    DocumentStatus,
    ReviewStatus,
)

_PRELOADED_INTAKE = None
RETRY_DELAYS = (10, 60)


class ProcessingFailure(Exception):
    code = "processing_failure"
    retryable = False


class TransientProcessingFailure(ProcessingFailure):
    retryable = True


class StorageUnavailable(TransientProcessingFailure):
    code = "storage_unavailable"


class ProcessingTimeout(TransientProcessingFailure):
    code = "processing_timeout"


class InvalidDocument(ProcessingFailure):
    code = "invalid_document"


class DeterministicExtractionFailure(ProcessingFailure):
    code = "extraction_failed"


def preload_pipeline():
    """Initialize the model once before an RQ worker starts forking workhorses."""
    global _PRELOADED_INTAKE
    if _PRELOADED_INTAKE is None:
        _PRELOADED_INTAKE = DocumentIntake()
    return _PRELOADED_INTAKE


def _now():
    return datetime.now(timezone.utc)


def _safe_message(exc):
    messages = {
        "storage_unavailable": "Storage operation temporarily unavailable",
        "processing_timeout": "Document processing timed out",
        "invalid_document": "Document is invalid or unsupported",
        "extraction_failed": "Document content could not be processed",
        "processing_failure": "Document processing failed",
    }
    return messages.get(getattr(exc, "code", ""), f"Processing failed ({exc.__class__.__name__})")


def _event(event, **fields):
    payload = {"event": event, "timestamp": _now().isoformat(), **{k: v for k, v in fields.items() if v is not None}}
    logging.getLogger("orin.jobs").info(json.dumps(payload, sort_keys=True, default=str))


def process_document_async(job_id):
    backend = current_app.config.get("JOB_BACKEND", "thread")
    if backend == "sync":
        _mark_queued(job_id)
        return _process_document(job_id)
    if backend == "rq":
        return enqueue_rq(job_id)
    app = current_app._get_current_object()
    _mark_queued(job_id)
    thread = threading.Thread(target=_process_with_app, args=(app, job_id), daemon=True)
    thread.start()
    return thread


def enqueue_rq(job_id):
    from redis import Redis
    from rq import Queue, Retry
    from rq.exceptions import NoSuchJobError
    from rq.job import Job, JobStatus

    # Upload, redrive, and reconciliation share this row lock with the delivery's lease claim.
    job = _lock_job(job_id)
    if (job is None or job.lease_token is not None
            or job.status not in (DocumentJobStatus.PENDING, DocumentJobStatus.QUEUED)):
        db.session.rollback()
        return None
    retries = job.max_attempts - job.attempts - 1
    if retries < 0:
        db.session.rollback()
        return None
    rq_id = job.rq_job_id or rq_job_id(job.id)
    document_id, correlation_id = job.document_id, job.correlation_id
    try:
        with Redis.from_url(current_app.config["REDIS_URL"], socket_connect_timeout=5, socket_timeout=5) as connection:
            try:
                rq_job = Job.fetch(rq_id, connection=connection)
            except NoSuchJobError:
                queue = Queue(current_app.config["RQ_QUEUE"], connection=connection)
                rq_job = queue.enqueue(
                    "orin.app.processors.worker.process_document_job",
                    job_id,
                    job_id=rq_id,
                    job_timeout=int(current_app.config["JOB_TIMEOUT_SECONDS"]),
                    retry=Retry(max=retries, interval=list(RETRY_DELAYS[min(job.attempts, len(RETRY_DELAYS) - 1):]))
                    if retries else None,
                    result_ttl=86400,
                    failure_ttl=604800,
                    meta={"database_job_id": job_id, "correlation_id": correlation_id,
                          "attempt_budget": "remaining"},
                )
            else:
                if (job.status != DocumentJobStatus.PENDING
                        or rq_job.get_status(refresh=False) != JobStatus.QUEUED):
                    db.session.rollback()
                    return None
            _mark_queued(job_id)
    except Exception:
        db.session.rollback()
        raise
    _event("job_queued", job_id=job_id, document_id=document_id, correlation_id=correlation_id, rq_job_id=rq_id)
    return rq_job


def process_document_job(job_id):
    """RQ import target. Transient failures deliberately escape for RQ Retry."""
    from .. import create_app

    app = create_app()
    with app.app_context():
        return _process_document(job_id)


def _process_with_app(app, job_id):
    with app.app_context():
        try:
            return _process_document(job_id)
        except TransientProcessingFailure:
            return None


def _worker_name():
    try:
        from rq import get_current_job
        rq_job = get_current_job()
        if rq_job and rq_job.worker_name:
            return f"{rq_job.worker_name}:{os.getpid()}"
    except Exception:
        pass
    return f"{socket.gethostname()}:{os.getpid()}"


def _rq_attempt_number(job: DocumentJob) -> int | None:
    from rq import get_current_job

    delivery = get_current_job()
    if delivery is None:
        return None
    number = job.max_attempts - (delivery.retries_left or 0)
    if job.attempts and delivery.meta.get("attempt_budget") != "remaining":
        # Legacy redispatch reset the RQ budget after abandoning a SQL attempt.
        # RQ keeps created_at across native retries but assigns it anew on redispatch.
        prior = db.session.execute(
            select(DocumentJobAttempt.attempt_number)
            .where(DocumentJobAttempt.job_id == job.id, DocumentJobAttempt.status == "abandoned",
                   DocumentJobAttempt.finished_at <= delivery.created_at.replace(tzinfo=None))
            .order_by(DocumentJobAttempt.attempt_number.desc()).limit(1)
        ).scalar_one_or_none()
        number = min(job.max_attempts, number + (prior or 0))
    return number


def _heartbeat(app, job_id, attempt_id, lease_token, interval, stop):
    while not stop.wait(interval):
        now = _now()
        with app.app_context():
            db.session.execute(
                update(DocumentJob).where(DocumentJob.id == job_id, DocumentJob.lease_token == lease_token).values(heartbeat_at=now)
            )
            db.session.execute(
                update(DocumentJobAttempt).where(
                    DocumentJobAttempt.id == attempt_id, DocumentJobAttempt.lease_token == lease_token
                ).values(heartbeat_at=now)
            )
            db.session.commit()


def _start_attempt(job, doc, attempt_number=None):
    now = _now()
    lease_token = uuid.uuid4().hex
    job.attempts = attempt_number if attempt_number is not None else job.attempts + 1
    job.status = DocumentJobStatus.PROCESSING
    job.started_at = job.started_at or now
    job.heartbeat_at = now
    job.lease_token = lease_token
    job.retry_at = None
    job.failure_kind = None
    job.last_error = None
    doc.status = DocumentStatus.PROCESSING
    doc.error_message = None
    attempt = DocumentJobAttempt(
        job_id=job.id,
        attempt_number=job.attempts,
        worker_name=_worker_name(),
        status="processing",
        lease_token=lease_token,
        started_at=now,
        heartbeat_at=now,
    )
    db.session.add(attempt)
    db.session.commit()
    return attempt, lease_token


def _result_exists(doc):
    key = doc.result_storage_key
    if not key:
        return False
    try:
        return get_storage_backend().exists(key) if key.startswith("s3://") else os.path.exists(key)
    except Exception:
        return False


def _lock_document(document_id):
    return db.session.get(Document, document_id, with_for_update=True, populate_existing=True)


def _reviewed_result(doc):
    return doc.status == DocumentStatus.COMPLETED and doc.review_status == ReviewStatus.REVIEWED


def _retire_if_reviewed(job, doc):
    if not _reviewed_result(doc):
        return False
    now = _now()
    message = "A completed, reviewed result supersedes this job"
    if job.status == DocumentJobStatus.PROCESSING:
        attempt = DocumentJobAttempt.query.filter_by(job_id=job.id, lease_token=job.lease_token).one_or_none()
        if attempt is not None:
            attempt.status = "abandoned"
            attempt.finished_at = now
            attempt.retryable = False
            attempt.error_code = attempt.termination_reason = "document_reviewed"
            attempt.error_message = message
    job.status = DocumentJobStatus.FAILED
    job.failure_kind = "document_reviewed"
    job.last_error = message
    job.finished_at = now
    job.retry_at = job.heartbeat_at = job.lease_token = None
    db.session.commit()
    return True


def _process_document(job_id):
    job = _lock_job(job_id)
    if not job or job.status == DocumentJobStatus.FAILED:
        return None
    doc = _lock_document(job.document_id)
    if not doc:
        _mark_terminal(job_id, "document_missing", "Document not found")
        return None
    if job.status == DocumentJobStatus.COMPLETED and (_reviewed_result(doc) or _result_exists(doc)):
        return doc.id
    expected_attempt = _rq_attempt_number(job)
    if expected_attempt is not None and expected_attempt <= job.attempts:
        db.session.rollback()
        return None
    if job.status == DocumentJobStatus.RETRY_SCHEDULED:
        # Claim a retry in the same transaction that checks for a terminal job.
        job.queued_at = _now()
    lease_cutoff = _now() - timedelta(seconds=int(current_app.config["JOB_LEASE_SECONDS"]))
    comparable_cutoff = (
        lease_cutoff.replace(tzinfo=None) if job.heartbeat_at and job.heartbeat_at.tzinfo is None else lease_cutoff
    )
    if (job.status == DocumentJobStatus.PROCESSING and job.heartbeat_at
            and job.heartbeat_at >= comparable_cutoff and expected_attempt is None):
        db.session.rollback()
        return None
    if _retire_if_reviewed(job, doc):
        return None
    if job.status == DocumentJobStatus.PROCESSING:
        # The owner's lease expired, or RQ is delivering a later retry after a
        # database outage prevented the prior attempt from recording its failure.
        exhausted = job.attempts >= job.max_attempts
        prior = DocumentJobAttempt.query.filter_by(job_id=job.id, attempt_number=job.attempts).first()
        if prior and prior.status == "processing":
            prior.status = "abandoned"
            prior.finished_at = _now()
            prior.retryable = not exhausted
            prior.error_code = "worker_lost"
            prior.error_message = "Superseded by a replacement attempt"
            prior.termination_reason = "retry_reclaimed"
        if exhausted:
            job.status = DocumentJobStatus.FAILED
            job.failure_kind = "worker_lost"
            job.last_error = "Worker heartbeat lease expired after all attempts"
            job.heartbeat_at = None
            job.lease_token = None
            job.finished_at = _now()
            doc.status = DocumentStatus.FAILED
            doc.error_message = job.last_error
            db.session.commit()
            return None
    attempt, lease_token = _start_attempt(job, doc, expected_attempt)
    app = current_app._get_current_object()
    stop = threading.Event()
    heartbeat = threading.Thread(
        target=_heartbeat,
        args=(app, job.id, attempt.id, lease_token, int(current_app.config["JOB_HEARTBEAT_SECONDS"]), stop),
        daemon=True,
    )
    heartbeat.start()
    started = time.monotonic()
    _event("job_started", job_id=job.id, document_id=doc.id, correlation_id=job.correlation_id,
           attempt=attempt.attempt_number, worker=attempt.worker_name, stage="analysis")
    try:
        result = _analyze_and_publish(job, doc, lease_token)
        duration = int((time.monotonic() - started) * 1000)
        attempt.status = "completed"
        attempt.finished_at = _now()
        attempt.duration_ms = duration
        attempt.retryable = False
        job.status = DocumentJobStatus.COMPLETED
        job.finished_at = _now()
        job.heartbeat_at = None
        job.lease_token = None
        doc.status = DocumentStatus.COMPLETED
        db.session.add(AuditEvent(tenant_id=job.tenant_id, document_id=doc.id, action="document.processed",
                                  details={"job_id": job.id, "attempt": attempt.attempt_number}))
        db.session.commit()
        _event("job_finished", job_id=job.id, document_id=doc.id, correlation_id=job.correlation_id,
               attempt=attempt.attempt_number, worker=attempt.worker_name, duration_ms=duration, outcome="completed")
        return result
    except Exception as raw_exc:
        db.session.rollback()
        job = _lock_job(job_id)
        if job is None or job.lease_token != lease_token or job.status != DocumentJobStatus.PROCESSING:
            db.session.rollback()
            return None
        doc = _lock_document(job.document_id)
        if _retire_if_reviewed(job, doc):
            return None
        exc = _classify_exception(raw_exc)
        duration = int((time.monotonic() - started) * 1000)
        retryable = exc.retryable and job.attempts < job.max_attempts
        attempt.status = "retry_scheduled" if retryable else "failed"
        attempt.finished_at = _now()
        attempt.duration_ms = duration
        attempt.retryable = retryable
        attempt.error_code = exc.code
        attempt.error_message = _safe_message(exc)
        attempt.termination_reason = "transient_failure" if retryable else "terminal_failure"
        job.last_error = _safe_message(exc)
        job.failure_kind = exc.code
        job.heartbeat_at = None
        job.lease_token = None
        if retryable:
            delay = RETRY_DELAYS[min(job.attempts - 1, len(RETRY_DELAYS) - 1)]
            job.status = DocumentJobStatus.RETRY_SCHEDULED
            job.retry_at = _now() + timedelta(seconds=delay)
            doc.status = DocumentStatus.PENDING
        else:
            job.status = DocumentJobStatus.FAILED
            job.finished_at = _now()
            doc.status = DocumentStatus.FAILED
            doc.error_message = _safe_message(exc)
        db.session.commit()
        _event("job_finished", job_id=job.id, document_id=doc.id, correlation_id=job.correlation_id,
               attempt=attempt.attempt_number, worker=attempt.worker_name, duration_ms=duration,
               retry_count=max(0, job.attempts - 1), outcome=attempt.status, error_type=exc.code)
        if retryable:
            raise exc
        return None
    finally:
        stop.set()
        heartbeat.join(timeout=2)


def _lock_job(job_id):
    with db.session.no_autoflush:
        return db.session.execute(
            select(DocumentJob).where(DocumentJob.id == job_id)
            .with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()


def _analyze_and_publish(job, doc, lease_token):
    source_key = doc.source_storage_key or doc.storage_key or doc.stored_path
    intake = preload_pipeline()
    try:
        with local_file_for_processing(source_key) as source_path:
            record = intake.analyze(source_path, original_name=doc.original_name)
    except (TimeoutError,) as exc:
        raise ProcessingTimeout(str(exc)) from exc
    except (OSError, ConnectionError) as exc:
        raise StorageUnavailable(str(exc)) from exc
    if record.error:
        raise DeterministicExtractionFailure(record.error)

    doc.document_type = record.doc_type
    doc.execution_status = record.status
    doc.vendor = record.vendor or "Unknown"
    doc.retention_category = _determine_retention(record.doc_type, record.date_metadata)
    if record.date_metadata.get("effective_date"):
        doc.effective_date = datetime.strptime(record.date_metadata["effective_date"], "%Y-%m-%d").date()
    if record.date_metadata.get("expiration_date"):
        doc.expiration_date = datetime.strptime(record.date_metadata["expiration_date"], "%Y-%m-%d").date()
    for field in ("renewal_date", "review_date", "termination_date"):
        if record.date_metadata.get(field):
            setattr(doc, field, datetime.strptime(record.date_metadata[field], "%Y-%m-%d").date())
    doc.extracted_text = record.text_content
    filename = intake.generate_filename_from_original(record, doc.original_name, unique_id=doc.id)
    doc.metadata_json = {
        "document_type": record.doc_type, "execution_status": record.status, "vendor": record.vendor,
        "date_str": record.date_str, "date_metadata": record.date_metadata,
        "vendor_evidence": record.vendor_evidence,
        "signature_analysis": record.signature_analysis, "retention_category": doc.retention_category,
    }
    doc.generated_filename = filename
    if not record.vendor or record.signature_analysis.get("review_required"):
        doc.review_status = ReviewStatus.NEEDS_REVIEW

    # A job-scoped staging file makes a partially-written artifact unpublishable.
    suffix = os.path.splitext(filename)[1]
    with tempfile.NamedTemporaryFile(prefix=f"job-{job.id}-attempt-{job.attempts}-", suffix=suffix, delete=False) as staged:
        staged_path = staged.name
    try:
        with local_file_for_processing(source_key) as source_path, open(source_path, "rb") as source, open(staged_path, "wb") as target:
            while chunk := source.read(1024 * 1024):
                target.write(chunk)
        locked_job = _lock_job(job.id)
        if locked_job is None:
            raise TransientProcessingFailure("attempt job no longer exists")
        if job.lease_token != lease_token or job.status != DocumentJobStatus.PROCESSING:
            raise TransientProcessingFailure("attempt lease is no longer active")
        # A legacy sibling has a different job row. Lock the document without
        # flushing or replacing this attempt's staged metadata.
        with db.session.no_autoflush:
            disposition = db.session.execute(
                select(Document.status, Document.review_status).where(Document.id == doc.id).with_for_update()
            ).one()
        if _reviewed_result(disposition):
            raise ProcessingFailure("Document already has a reviewed result")
        result_key = get_storage_backend().publish_result(staged_path, doc.id, filename)
    except (OSError, ConnectionError) as exc:
        raise StorageUnavailable(str(exc)) from exc
    finally:
        if os.path.exists(staged_path):
            os.remove(staged_path)
    doc.result_storage_key = result_key
    doc.stored_path = result_key
    doc.storage_key = result_key
    doc.processed_folder = record.status
    return doc.id


def _classify_exception(exc):
    if isinstance(exc, ProcessingFailure):
        return exc
    if isinstance(exc, (TimeoutError, JobTimeoutException)):
        return ProcessingTimeout(str(exc))
    if isinstance(exc, (OSError, ConnectionError)):
        return StorageUnavailable(str(exc))
    return DeterministicExtractionFailure(str(exc))


def _mark_queued(job_id):
    job = db.session.get(DocumentJob, job_id)
    if not job:
        return
    job.status = DocumentJobStatus.QUEUED
    job.queued_at = _now()
    job.retry_at = None
    job.rq_job_id = job.rq_job_id or rq_job_id(job.id)
    db.session.commit()


def _mark_terminal(job_id, code, message):
    job = db.session.get(DocumentJob, job_id)
    if not job:
        return
    doc = db.session.get(Document, job.document_id)
    job.status = DocumentJobStatus.FAILED
    job.failure_kind = code
    job.last_error = message[:500]
    job.finished_at = _now()
    if doc:
        doc.status = DocumentStatus.FAILED
        doc.error_message = message[:500]
    db.session.commit()


def _determine_retention(doc_type, date_metadata):
    return Config.get().get_retention_category(doc_type, bool(date_metadata.get("expiration_date")))
