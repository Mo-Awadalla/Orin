"""Document recovery against an isolated PostgreSQL schema and a private Redis server."""
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import pytest
from flask_migrate import upgrade
from redis import Redis
from rq import Queue, Retry, SimpleWorker
from rq.executions import Execution
from rq.job import Job, JobStatus
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from orin.app import create_app
from orin.app.extensions import db
from orin.app.job_ids import rq_job_id
from orin.app.jobs import reconcile_jobs, redrive_job
from orin.app.models import Document, DocumentJob, DocumentJobAttempt, DocumentStatus, ReviewStatus, Tenant
from orin.app.models import DocumentJobStatus as Status
from orin.app.processors.worker import StorageUnavailable, enqueue_rq
from orin.config import Config
from orin.intake import DocumentIntake


SIGNED_AGREEMENT = (
    b"Master Services Agreement\nSupplier: Juniper Reach LLC\nCustomer: Mallow Bay Inc.\n/s/ Avery Cole\n"
)


def offline_source(*args, **kwargs):
    raise OSError("Synthetic source storage is offline")


@pytest.fixture
def recovery(tmp_path, monkeypatch):
    from orin.app.processors import worker
    monkeypatch.setattr(worker, "preload_pipeline", lambda: SimpleNamespace(analyze=offline_source))
    url = os.environ.get("ORIN_AGENT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set ORIN_AGENT_TEST_DATABASE_URL to a PostgreSQL test database")
    monkeypatch.setattr(Config, "_instance", replace(Config.get(), RFDETR_MODEL_PATH="", SMALL_LM_ENABLED=False))
    base = make_url(url)
    assert base.get_backend_name() == "postgresql"
    schema = "recovery_" + uuid4().hex
    engine = create_engine(base)
    with engine.begin() as connection:
        connection.execute(CreateSchema(schema))
    # Unix sockets have a short path limit on macOS; pytest temp paths may exceed it.
    with TemporaryDirectory(prefix="orin-rq-", dir="/tmp") as sockets:
        sock = Path(sockets) / "redis.sock"
        server = subprocess.Popen(["redis-server", "--port", "0", "--unixsocket", str(sock),
                                   "--save", "", "--appendonly", "no", "--dir", str(tmp_path)],
                                  stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 3
            while not sock.exists():
                assert server.poll() is None and time.monotonic() < deadline, "private Redis failed to start"
                time.sleep(.01)
            isolated = base.update_query_dict({"options": f"-csearch_path={schema}"})
            for key, value in {"DATABASE_URL": isolated.render_as_string(hide_password=False),
                               "REDIS_URL": "unix://" + str(sock), "JOB_BACKEND": "rq",
                               "UPLOAD_FOLDER": str(tmp_path), "AUTO_CREATE_DB": "0",
                               "SECRET_KEY": uuid4().hex, "APP_ENV": "local", "FLASK_ENV": "local"}.items():
                monkeypatch.setenv(key, value)
            app = create_app()
            with app.app_context(), Redis.from_url(app.config["REDIS_URL"]) as redis:
                upgrade(directory=str(Path(__file__).resolve().parents[2] / "migrations"))
                try:
                    yield app, Queue(app.config["RQ_QUEUE"], connection=redis)
                finally:
                    db.session.remove()
                    db.engine.dispose()
        finally:
            server.terminate()
            server.wait(timeout=3)
            with engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
            engine.dispose()


def new_job(doc=None, **fields):
    if doc is None:
        doc = Document(original_name="synthetic.txt", stored_path="absent-fixture-file.txt")
        db.session.add(doc)
    job = DocumentJob(document=doc, backend="rq", correlation_id="synthetic-recovery", **fields)
    db.session.add(job)
    db.session.commit()
    return job


def test_lost_enqueue_ack_is_repaired_without_second_delivery(recovery, monkeypatch):
    _, queue = recovery
    job = new_job()
    send = Queue.enqueue

    def lose_ack(*args, **kwargs):
        send(*args, **kwargs)
        raise ConnectionError("Lost reply after Redis accepted the delivery")

    with monkeypatch.context() as patch:
        patch.setattr(Queue, "enqueue", lose_ack)
        with pytest.raises(ConnectionError):
            enqueue_rq(job.id)
    assert job.status == Status.PENDING
    reconcile_jobs()
    reconcile_jobs()
    db.session.refresh(job)
    assert job.status == Status.QUEUED
    assert queue.job_ids == [job.rq_job_id]


def test_late_enqueue_ack_cannot_reset_a_worker_claim(recovery, monkeypatch):
    app, queue = recovery
    job_id = new_job().id
    accepted, finish_ack = threading.Event(), threading.Event()
    send = Queue.enqueue
    sender_pid = None

    def delay_ack(*args, **kwargs):
        nonlocal sender_pid
        sender_pid = db.session.scalar(text("SELECT pg_backend_pid()"))
        sent = send(*args, **kwargs)
        accepted.set()
        assert finish_ack.wait(8)
        return sent

    def dispatch():
        with app.app_context():
            enqueue_rq(job_id)

    def deliver():
        delivery = queue.fetch_job(queue.job_ids[0])
        with pytest.raises(StorageUnavailable):
            delivery.perform()

    monkeypatch.setattr(Queue, "enqueue", delay_ack)
    with ThreadPoolExecutor(2) as workers:
        sender = workers.submit(dispatch)
        assert accepted.wait(5)
        receiver = workers.submit(deliver)
        try:
            deadline = time.monotonic() + 5
            while not receiver.done():
                db.session.rollback()  # PostgreSQL caches pg_stat_activity for a transaction.
                if db.session.scalar(text("SELECT EXISTS (SELECT FROM pg_stat_activity WHERE "
                                          ":sender = ANY(pg_blocking_pids(pid)))"), {"sender": sender_pid}):
                    break
                assert time.monotonic() < deadline, "worker neither claimed the job nor waited for its row lock"
                time.sleep(.01)
        finally:
            finish_ack.set()
        sender.result(5)
        receiver.result(5)
    job = db.session.get(DocumentJob, job_id)
    assert job.status == Status.RETRY_SCHEDULED and job.retry_at is not None
    assert [attempt.status for attempt in job.attempt_history] == ["retry_scheduled"]


def test_old_delivery_cannot_spend_a_scheduled_retry(recovery):
    _, queue = recovery
    job = new_job()
    delivery = enqueue_rq(job.id)
    with pytest.raises(StorageUnavailable):
        delivery.perform()
    db.session.refresh(job)
    first_deadline = job.retry_at
    delivery.perform()  # A duplicate of delivery one is not the native retry.
    db.session.refresh(job)
    assert (job.status, job.attempts, job.retry_at) == (Status.RETRY_SCHEDULED, 1, first_deadline)
    with queue.connection.pipeline() as pipeline:
        delivery.retry(queue, pipeline)
        pipeline.execute()
    retry = queue.scheduled_job_registry.requeue(delivery.id)
    with pytest.raises(StorageUnavailable):
        retry.perform()
    db.session.refresh(job)
    assert job.attempts == 2 and job.retry_at > first_deadline


def test_broker_retry_before_first_sql_claim_cannot_reuse_its_generation(recovery):
    _, queue = recovery
    job = new_job()
    first = enqueue_rq(job.id)
    with queue.connection.pipeline() as pipe:
        first.retry(queue, pipe)  # The first delivery failed before reaching PostgreSQL.
        pipe.execute()
    second = queue.scheduled_job_registry.requeue(first.id)
    with pytest.raises(StorageUnavailable):
        second.perform()
    second.perform()
    db.session.refresh(job)
    assert job.status == Status.RETRY_SCHEDULED
    assert [attempt.attempt_number for attempt in job.attempt_history] == [2]
    with queue.connection.pipeline() as pipe:
        second.retry(queue, pipe)
        pipe.execute()
    queue.scheduled_job_registry.requeue(second.id).perform()
    db.session.refresh(job)
    assert job.status == Status.FAILED
    assert [attempt.attempt_number for attempt in job.attempt_history] == [2, 3]


def test_upgrade_settles_unattributed_legacy_delivery_without_reusing_an_attempt(recovery):
    _, queue = recovery
    job = new_job(status=Status.QUEUED, attempts=1)
    job.rq_job_id = rq_job_id(job.id)
    delivery_args = ("orin.app.processors.worker.process_document_job", job.id)
    lost = queue.enqueue(*delivery_args, job_id=job.rq_job_id, retry=Retry(max=2, interval=[1, 2]))
    queue.remove(lost)
    lost.delete()
    recorded_end = lost.created_at - timedelta(minutes=5)
    db.session.add(DocumentJobAttempt(
        job_id=job.id, attempt_number=1, status="abandoned", lease_token="legacy-first",
        started_at=recorded_end - timedelta(minutes=1), finished_at=recorded_end,
        retryable=True, termination_reason="worker_lost",
    ))
    db.session.commit()
    replacement = queue.enqueue(*delivery_args, job_id=job.rq_job_id, retry=Retry(max=2, interval=[1, 2]))

    lost.perform()
    db.session.refresh(job)
    assert (job.status, job.attempts) == (Status.QUEUED, 1)

    worker = SimpleWorker([queue], connection=queue.connection)
    assert worker.work(burst=True, max_jobs=1)
    replacement.refresh()
    assert replacement.get_status() == JobStatus.FINISHED
    assert reconcile_jobs()["delivery_failed"] == 1
    db.session.refresh(job)
    assert (job.status, job.failure_kind, job.attempts) == (Status.FAILED, "delivery_failed", 1)
    assert job.document.status == DocumentStatus.FAILED
    assert [(a.attempt_number, a.status) for a in job.attempt_history] == [(1, "abandoned")]
    assert not queue.job_ids

    child, created = redrive_job(job)
    assert created and child.id != job.id and child.parent_job_id == job.id
    enqueue_rq(child.id)
    assert queue.job_ids == [child.rq_job_id]


def test_scan_of_old_retry_cannot_release_new_delay(recovery, monkeypatch):
    _, queue = recovery
    job = new_job()
    first = enqueue_rq(job.id)
    with pytest.raises(StorageUnavailable):
        first.perform()
    with queue.connection.pipeline() as pipeline:
        first.retry(queue, pipeline)
        pipeline.execute()
    retry = queue.scheduled_job_registry.requeue(first.id)
    fetch = Job.fetch
    advanced = False

    def finish_next_attempt(*args, **kwargs):
        nonlocal advanced
        observation = fetch(*args, **kwargs)
        if not advanced:
            advanced = True
            with pytest.raises(StorageUnavailable):
                retry.perform()
        return observation

    monkeypatch.setattr(Job, "fetch", finish_next_attempt)
    reconcile_jobs()
    db.session.refresh(job)
    assert job.status == Status.RETRY_SCHEDULED and job.retry_at is not None
    assert [attempt.attempt_number for attempt in job.attempt_history] == [1, 2]


def test_reconcile_distinguishes_unowned_ended_missing_and_unreadable(recovery):
    app, queue = recovery
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    rows = {}
    for state in ("registered", "orphaned", "ended", "absent", "scheduled", "finished"):
        job = new_job()
        delivery = enqueue_rq(job.id)
        queue.remove(delivery)
        if state == "absent":
            delivery.delete()
        else:
            delivery.set_status({"registered": JobStatus.FAILED, "orphaned": JobStatus.STARTED,
                                 "ended": JobStatus.FAILED, "scheduled": JobStatus.SCHEDULED,
                                 "finished": JobStatus.FINISHED}[state])
            if state == "registered":
                with queue.connection.pipeline() as pipe:
                    Execution.create(delivery, 60, pipe)
                    pipe.execute()
        job.status, job.heartbeat_at, job.lease_token = Status.PROCESSING, old, state
        job.attempts = 1
        job.document.status = DocumentStatus.PROCESSING
        db.session.commit()
        rows[state] = job

    good_url = app.config["REDIS_URL"]
    app.config["REDIS_URL"] = good_url + "-unreachable"
    assert reconcile_jobs()["broker_unavailable"] == len(rows)
    for state, job in rows.items():
        db.session.refresh(job)
        assert (job.status, job.lease_token) == (Status.PROCESSING, state)
    app.config["REDIS_URL"] = good_url
    reconcile_jobs()
    for state in ("registered", "orphaned", "scheduled", "finished"):
        assert (rows[state].status, rows[state].lease_token) == (Status.PROCESSING, state)
        assert rows[state].document.status == DocumentStatus.PROCESSING
    assert rows["ended"].status == Status.FAILED and rows["ended"].document.status == DocumentStatus.FAILED
    assert rows["absent"].status == Status.QUEUED and rows["absent"].lease_token is None
    assert queue.job_ids == [rows["absent"].rq_job_id]
    assert rows["absent"].document.status == DocumentStatus.PENDING
    queue.fetch_job(rows["absent"].rq_job_id).cancel()
    reconcile_jobs()
    assert rows["absent"].status == Status.FAILED
    assert rows["absent"].failure_kind == "delivery_failed"
    assert rows["absent"].document.status == DocumentStatus.FAILED


@pytest.mark.parametrize(("sibling_status", "document_status"), [
    (None, DocumentStatus.FAILED),
    (Status.QUEUED, DocumentStatus.PENDING),
    (Status.PROCESSING, DocumentStatus.PROCESSING),
])
def test_undelivered_job_settles_document_from_its_remaining_work(recovery, sibling_status, document_status):
    doc = Document(original_name="synthetic.txt", stored_path="synthetic.txt", status=DocumentStatus.PROCESSING)
    job = new_job(doc)
    enqueue_rq(job.id).cancel()
    if sibling_status is not None:
        sibling = new_job(doc, status=sibling_status)
        if sibling_status == Status.PROCESSING:
            sibling.lease_token = "remaining-owner"
            sibling.heartbeat_at = datetime.now(timezone.utc)
            db.session.commit()
        else:
            enqueue_rq(sibling.id)

    assert reconcile_jobs()["delivery_failed"] == 1
    db.session.refresh(job)
    assert (job.status, job.failure_kind) == (Status.FAILED, "delivery_failed")
    assert job.document.status == document_status
    if sibling_status is not None:
        db.session.refresh(sibling)
        assert sibling.status == sibling_status
        assert sibling.lease_token == ("remaining-owner" if sibling_status == Status.PROCESSING else None)


def test_ended_delivery_is_failed_but_missing_retry_waits_for_its_deadline(recovery):
    _, queue = recovery
    ended = new_job()
    delivery = enqueue_rq(ended.id)
    delivery.cancel()
    now = datetime.now(timezone.utc)
    future = new_job(status=Status.RETRY_SCHEDULED, attempts=1, retry_at=now + timedelta(minutes=5))
    due = new_job(status=Status.RETRY_SCHEDULED, attempts=1, retry_at=now - timedelta(minutes=5))
    reconcile_jobs()
    assert ended.status == Status.FAILED and ended.failure_kind == "delivery_failed"
    assert ended.document.status == DocumentStatus.FAILED and not ended.attempt_history
    assert future.status == Status.RETRY_SCHEDULED and future.retry_at is not None
    assert due.status == Status.QUEUED and due.retry_at is None
    assert queue.job_ids == [due.rq_job_id]


def test_concurrent_redrives_share_active_job_and_cannot_reopen_reviewed_result(recovery, tmp_path):
    app, queue = recovery
    parent = new_job(status=Status.FAILED)
    other = new_job(parent.document, status=Status.FAILED)
    parent_ids = (parent.id, other.id)
    barrier = threading.Barrier(2)

    def redrive(parent_id):
        with app.app_context():
            failed = db.session.get(DocumentJob, parent_id)
            barrier.wait(5)
            child, created = redrive_job(failed)
            return child.id, created

    with ThreadPoolExecutor(2) as workers:
        one, two = workers.map(redrive, parent_ids)
    assert one[0] == two[0] and {one[1], two[1]} == {False, True}
    child = db.session.get(DocumentJob, one[0])
    assert queue.job_ids == [child.rq_job_id]
    result = tmp_path / "reviewed.txt"
    result.write_bytes(b"reviewed fixture")
    child.status = Status.COMPLETED
    child.document.status = DocumentStatus.COMPLETED
    child.document.review_status = ReviewStatus.REVIEWED
    child.document.result_storage_key = str(result)
    db.session.commit()
    with pytest.raises(ValueError):
        redrive_job(parent)
    assert DocumentJob.query.count() == 3 and queue.job_ids == [child.rq_job_id]
    assert child.document.status == DocumentStatus.COMPLETED and result.read_bytes() == b"reviewed fixture"


def test_redrive_does_not_return_or_replace_an_inconsistent_active_job(recovery):
    _, queue = recovery
    parent = new_job(status=Status.FAILED)
    unrelated = Tenant(name="Separate synthetic team", slug="separate-synthetic-team")
    db.session.add(unrelated)
    db.session.commit()
    active = new_job(parent.document, status=Status.QUEUED, tenant_id=unrelated.id)
    with pytest.raises(ValueError):
        redrive_job(parent)
    assert {job.id for job in parent.document.jobs} == {parent.id, active.id}
    assert active.status == Status.QUEUED and not queue.job_ids


def test_native_worker_timeout_schedules_one_fenced_retry(recovery, monkeypatch):
    from orin.app.processors import worker
    from orin.app.worker import CapableWorker

    app, queue = recovery
    app.config["JOB_TIMEOUT_SECONDS"] = 1

    def slow_read(*args, **kwargs):
        threading.Event().wait(4)
        raise AssertionError("RQ did not interrupt analysis")

    monkeypatch.setattr(worker, "preload_pipeline", lambda: SimpleNamespace(analyze=slow_read))
    job = new_job()
    delivery = enqueue_rq(job.id)
    CapableWorker([queue], connection=queue.connection).work(burst=True, max_jobs=1)
    db.session.refresh(job)
    assert (job.status, job.failure_kind, job.lease_token) == (Status.RETRY_SCHEDULED, "processing_timeout", None)
    assert [(a.status, a.retryable) for a in job.attempt_history] == [("retry_scheduled", True)]
    assert queue.scheduled_job_registry.get_job_ids() == [delivery.id]


def test_superseded_publisher_cannot_write_or_clear_replacement_lease(recovery, tmp_path, monkeypatch):
    from rq import get_current_job

    from orin.app.processors import worker

    _, queue = recovery
    source = tmp_path / "source.txt"
    source.write_bytes(SIGNED_AGREEMENT)
    record = DocumentIntake().analyze(str(source))
    job = new_job(Document(original_name="source.txt", stored_path=str(source)))
    first = enqueue_rq(job.id)
    entered = [threading.Event(), threading.Event()]
    resume = [threading.Event(), threading.Event()]

    def analyze(path, *, original_name):
        n = 2 - get_current_job().retries_left
        entered[n].set()
        assert resume[n].wait(8)
        vendor = ("Prior", "Replacement")[n]
        return replace(record, vendor=vendor, clean_vendor=vendor, text_content=vendor)

    intake = SimpleNamespace(analyze=analyze,
                             generate_filename_from_original=lambda record, *a, **kw: record.vendor + ".txt")
    monkeypatch.setattr(worker, "preload_pipeline", lambda: intake)
    with ThreadPoolExecutor(2) as workers:
        old = workers.submit(first.perform)
        try:
            assert entered[0].wait(5)
            native = queue.fetch_job(first.id)
            with queue.connection.pipeline() as pipeline:
                native.retry(queue, pipeline)
                pipeline.execute()
            later = workers.submit(queue.scheduled_job_registry.requeue(first.id).perform)
            assert entered[1].wait(5)
            db.session.refresh(job)
            owner = job.lease_token
            resume[0].set()
            old.result(5)
            db.session.refresh(job)
            assert (job.status, job.lease_token) == (Status.PROCESSING, owner)
            assert job.document.result_storage_key is None and job.document.extracted_text is None
            assert not (tmp_path / "results" / str(job.document_id) / "Prior.txt").exists()
        finally:
            for event in resume:
                event.set()
        later.result(5)
    db.session.refresh(job)
    assert job.status == Status.COMPLETED
    assert [a.status for a in job.attempt_history] == ["abandoned", "completed"]
    assert job.document.extracted_text == "Replacement"
    assert Path(job.document.result_storage_key).read_bytes() == source.read_bytes()


def test_legacy_sibling_cannot_publish_after_human_review(recovery, tmp_path, monkeypatch):
    from rq import get_current_job

    from orin.app.auth import issue_token
    from orin.app.models import User, UserRole
    from orin.app.processors import worker

    app, _ = recovery
    tenant = Tenant(name="Synthetic filing team", slug="filing-team")
    reviewer = User(tenant=tenant, role=UserRole.REVIEWER, name="Reviewer",
                    email="reviewer@example.test", password_hash="not-used")
    db.session.add(reviewer)
    db.session.commit()
    source = tmp_path / "case.txt"
    source.write_bytes(SIGNED_AGREEMENT)
    record = DocumentIntake().analyze(str(source))
    doc = Document(tenant_id=tenant.id, original_name="case.txt", stored_path=str(source))
    prior = new_job(doc, tenant_id=tenant.id)
    sibling = new_job(doc, tenant_id=tenant.id)
    first = enqueue_rq(prior.id)
    second = enqueue_rq(sibling.id)
    analyzing, resume = threading.Event(), threading.Event()

    def analyze(path, *, original_name):
        stale = get_current_job().id == first.id
        if stale:
            analyzing.set()
            assert resume.wait(8)
        vendor = "Stale" if stale else "Current"
        return replace(record, vendor=vendor, clean_vendor=vendor, text_content=vendor)

    intake = SimpleNamespace(analyze=analyze,
                             generate_filename_from_original=lambda record, *a, **kw: record.vendor + ".txt")
    monkeypatch.setattr(worker, "preload_pipeline", lambda: intake)
    with ThreadPoolExecutor(1) as workers:
        old = workers.submit(first.perform)
        try:
            assert analyzing.wait(5)
            second.perform()
            review = app.test_client().patch(f"/api/v1/documents/{doc.id}",
                                             headers={"Authorization": "Bearer " + issue_token(reviewer)},
                                             json={"mark_reviewed": True, "vendor": "Human correction"})
            assert review.status_code == 200
        finally:
            resume.set()
        old.result(5)
    db.session.refresh(doc)
    db.session.refresh(prior)
    assert (doc.status, doc.review_status, doc.vendor) == (
        DocumentStatus.COMPLETED, ReviewStatus.REVIEWED, "Human correction"
    )
    assert Path(doc.result_storage_key).name == "Current.txt"
    assert not (tmp_path / "results" / str(doc.id) / "Stale.txt").exists()
    assert prior.status == Status.FAILED and prior.lease_token is None
