import math
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import click
from flask.cli import AppGroup
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from .models import Outcome, Watch, WatchRun
from .provider import Evaluation, Provider, evaluate
from .schedule import next_due
from .sources import Snapshot, Sources, owner_is_active, read_sources, source_revisions
from .transport import REQUEST_SECONDS


LEASE_DURATION = timedelta(seconds=90)
REQUEST_DURATION = timedelta(seconds=REQUEST_SECONDS)
FAILURE_DELAY = timedelta(minutes=1)
watches_cli = AppGroup("watches")


@dataclass(frozen=True)
class Claim:
    watch_id: int
    scheduled_for: datetime
    token: str


@dataclass(frozen=True)
class Candidate:
    instruction: str
    kind: str
    prior: Snapshot | None
    sources: Sources | None
    send_before: float


def _now() -> datetime:
    return db.session.scalar(select(func.clock_timestamp()))


def _run_for_slot(watch_id: int, scheduled_for: datetime) -> WatchRun | None:
    return db.session.scalar(
        select(WatchRun).where(WatchRun.watch_id == watch_id, WatchRun.scheduled_for == scheduled_for).with_for_update()
    )


def _claim() -> Claim | None:
    with db.session.begin():
        now = _now()
        watch = db.session.scalar(
            select(Watch)
            .outerjoin(WatchRun, and_(WatchRun.watch_id == Watch.id, WatchRun.scheduled_for == Watch.next_due_at))
            .where(
                Watch.revoked_at.is_(None), Watch.next_due_at <= now,
                or_(WatchRun.id.is_(None), WatchRun.lease_expires_at <= now),
            )
            .order_by(Watch.next_due_at, Watch.id)
            .limit(1)
            .with_for_update(of=Watch, skip_locked=True)
        )
        if watch is None:
            return None
        run = _run_for_slot(watch.id, watch.next_due_at)
        now = _now()
        if run is not None and (run.outcome is not None or run.lease_expires_at > now):
            return None
        token = uuid.uuid4().hex
        if run is None:
            run = WatchRun(watch_id=watch.id, scheduled_for=watch.next_due_at, attempts=1)
            db.session.add(run)
        else:
            run.attempts += 1
        run.lease_token = token
        run.lease_expires_at = now + LEASE_DURATION
        return Claim(watch.id, watch.next_due_at, token)


def _owned_claim(claim: Claim) -> tuple[Watch, WatchRun] | None:
    watch = db.session.scalar(
        select(Watch).where(
            Watch.id == claim.watch_id, Watch.revoked_at.is_(None), Watch.next_due_at == claim.scheduled_for,
        ).with_for_update()
    )
    if watch is None:
        return None
    run = _run_for_slot(claim.watch_id, claim.scheduled_for)
    if run is None or run.lease_token != claim.token or run.lease_expires_at <= _now():
        return None
    return watch, run


def _read_candidate(claim: Claim) -> Candidate | None:
    with db.session.begin():
        owned = _owned_claim(claim)
        if owned is None:
            return None
        watch, run = owned
        sources = None
        if owner_is_active(watch.owner_id, watch.tenant_id):
            sources = read_sources(watch.tenant_id, watch.source_document_ids)
        observed_at = time.monotonic()
        budget = run.lease_expires_at - _now() - REQUEST_DURATION
        if budget <= timedelta(0):
            return None
        return Candidate(
            watch.instruction, watch.trigger["kind"], watch.prior_snapshot, sources,
            observed_at + budget.total_seconds(),
        )


def _evaluate_candidate(provider: Provider, candidate: Candidate) -> Evaluation:
    if candidate.sources is None:
        return Evaluation(Outcome.INCOMPLETE)
    snapshot = candidate.sources.snapshot
    if candidate.kind == "on_change":
        if candidate.prior is None:
            return Evaluation(Outcome.BASELINE)
        if candidate.prior == snapshot:
            return Evaluation(Outcome.UNCHANGED)
    if time.monotonic() >= candidate.send_before:
        return Evaluation(Outcome.INCOMPLETE)
    return evaluate(provider, candidate.instruction, candidate.kind, candidate.prior, snapshot)


def _publish(claim: Claim, candidate: Candidate, evaluation: Evaluation):
    with db.session.begin():
        owned = _owned_claim(claim)
        if owned is None:
            return
        watch, run = owned
        revisions = None
        if owner_is_active(watch.owner_id, watch.tenant_id):
            revisions = source_revisions(watch.tenant_id, watch.source_document_ids)
        now = _now()
        if run.lease_expires_at <= now:
            return
        if revisions is None or (candidate.sources is not None and candidate.sources.revisions != revisions):
            evaluation = Evaluation(Outcome.INCOMPLETE)
        if revisions is None:
            watch.prior_snapshot = None
        elif candidate.sources is not None and evaluation.outcome not in (Outcome.FAILED, Outcome.INCOMPLETE, Outcome.UNCHANGED):
            watch.prior_snapshot = candidate.sources.snapshot

        outcome = evaluation.outcome
        previous_outcome = watch.last_outcome
        watch.last_checked_at = now
        watch.last_outcome = outcome
        if outcome is Outcome.FAILED and previous_outcome is not Outcome.FAILED:
            click.echo(f"Watch {watch.id}: model evaluation failed; check provider settings and availability.", err=True)
        watch.next_due_at = next_due(watch.trigger, now)
        if outcome in (Outcome.INCOMPLETE, Outcome.FAILED):
            if watch.trigger["kind"] == "on_change":
                watch.next_due_at = now + FAILURE_DELAY
            elif run.attempts == 1:
                watch.next_due_at = claim.scheduled_for
                run.lease_token = uuid.uuid4().hex
                run.lease_expires_at = now + FAILURE_DELAY
                return
        if outcome is Outcome.UNCHANGED or (
            watch.trigger["kind"] == "on_change"
            and outcome in (Outcome.INCOMPLETE, Outcome.FAILED)
            and outcome == previous_outcome
        ):
            db.session.delete(run)
        else:
            run.finish(now, outcome, evaluation.report, evaluation.citations)


def _work_once(provider: Provider) -> bool:
    claim = _claim()
    if claim is None:
        return False
    candidate = _read_candidate(claim)
    if candidate is not None:
        evaluation = _evaluate_candidate(provider, candidate)
        _publish(claim, candidate, evaluation)
    return True


@watches_cli.command("work")
@click.option("--poll-seconds", default=5, show_default=True, type=click.FloatRange(0.1, 60))
def work(poll_seconds: float):
    if not math.isfinite(poll_seconds):
        raise click.BadParameter("Must be a finite number.", param_hint="--poll-seconds")
    if db.engine.dialect.name != "postgresql":
        raise click.ClickException("The watch worker requires PostgreSQL.")
    try:
        provider = Provider.from_env()
    except ValueError as error:
        raise click.ClickException(str(error)) from None
    while True:
        try:
            if _work_once(provider):
                continue
        except SQLAlchemyError:
            click.echo("Watch database operation failed; retrying.", err=True)
        finally:
            db.session.remove()
        time.sleep(poll_seconds)
