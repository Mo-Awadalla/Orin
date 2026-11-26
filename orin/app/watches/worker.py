import math
import time
from datetime import timedelta

import click
from flask.cli import AppGroup
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from ..agent.evidence import lock_owner
from ..agent.models import AgentTask, State
from ..agent.tasks import enqueue_task, supersede_watch_runs
from ..extensions import db
from .models import Outcome, Watch, WatchRun
from .schedule import next_due
from .sources import Comparison, lock_authorized_sources, snapshot_versions


FAILURE_DELAY = timedelta(minutes=1)
watches_cli = AppGroup("watches")


def _queue_observation(watch: Watch, run: WatchRun, comparison: Comparison, versions: dict[str, str]) -> None:
    supersede_watch_runs(watch.id, versions)
    task = enqueue_task(watch.owner_id, watch.tenant_id, watch.instruction, versions)
    db.session.flush()
    run.outcome, run.task_id, run.comparison = Outcome.OBSERVED, task.id, comparison
    db.session.add(run)
    db.session.flush()


def _work_once() -> bool:
    with db.session.begin():
        watch = db.session.scalar(
            select(Watch)
            .where(Watch.revoked_at.is_(None), Watch.next_due_at <= func.clock_timestamp())
            .order_by(Watch.next_due_at, Watch.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if watch is None:
            return False

        sources = (
            lock_authorized_sources(watch.tenant_id, watch.source_document_ids)
            if lock_owner(watch.owner_id, watch.tenant_id) else None
        )
        snapshot = sources.snapshot if sources is not None else None
        change = watch.trigger["kind"] == "on_change"
        prior = watch.prior_snapshot
        if prior is not None and [doc["document_id"] for doc in prior] != watch.source_document_ids:
            prior = watch.prior_snapshot = None
        observed_at = db.session.scalar(select(func.clock_timestamp()))
        run = WatchRun(watch_id=watch.id, scheduled_for=watch.next_due_at, finished_at=observed_at)

        pending = db.session.get(WatchRun, watch.pending_run_id) if watch.pending_run_id is not None else None
        if snapshot is None:
            outcome = Outcome.INCOMPLETE
            if sources is None:
                watch.prior_snapshot = None
                if pending is not None:
                    pending.superseded = True
                    watch.pending_run_id = None
        elif change and (prior is None or snapshot == prior):
            if pending is not None:
                pending.superseded = True
                watch.pending_run_id = None
            outcome = Outcome.BASELINE if prior is None else Outcome.UNCHANGED
            if prior is None:
                watch.prior_snapshot = snapshot
        else:
            versions = snapshot_versions(snapshot)
            pending_task = db.session.get(AgentTask, pending.task_id) if pending is not None else None
            if pending_task is not None and not pending.superseded and pending_task.source_versions == versions:
                outcome = Outcome.FAILED if pending_task.state == State.FAILED else Outcome.UNCHANGED
            else:
                comparison: Comparison = {"after": snapshot}
                if change:
                    assert prior is not None
                    comparison["before"] = prior
                _queue_observation(watch, run, comparison, versions)
                if change:
                    watch.pending_run_id = run.id
                outcome = Outcome.OBSERVED

        if outcome == Outcome.BASELINE or (outcome == Outcome.INCOMPLETE and (
            not change or watch.last_outcome != Outcome.INCOMPLETE
        )):
            run.outcome = outcome
            db.session.add(run)
        watch.last_checked_at = observed_at
        watch.last_outcome = outcome
        watch.next_due_at = (
            observed_at + FAILURE_DELAY if change and snapshot is None else next_due(watch.trigger, observed_at)
        )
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
