import math
import time
from datetime import timedelta

import click
from flask.cli import AppGroup
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from ..agent.evidence import lock_owner
from ..agent.tasks import enqueue_task
from ..extensions import db
from .models import Outcome, Watch, WatchRun
from .schedule import next_due
from .sources import Comparison, read_sources, snapshot_versions


FAILURE_DELAY = timedelta(minutes=1)
watches_cli = AppGroup("watches")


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

        ids = watch.source_document_ids
        snapshot = read_sources(watch.tenant_id, ids) if lock_owner(watch.owner_id, watch.tenant_id) else None
        change = watch.trigger["kind"] == "on_change"
        prior = watch.prior_snapshot
        if prior is not None and [doc["document_id"] for doc in prior] != ids:
            prior = None
        observed_at = db.session.scalar(select(func.clock_timestamp()))
        run = WatchRun(watch_id=watch.id, scheduled_for=watch.next_due_at, finished_at=observed_at)

        if snapshot is None:
            run.outcome = Outcome.INCOMPLETE
        elif change and prior is None:
            run.outcome = Outcome.BASELINE
        elif change and prior == snapshot:
            run.outcome = Outcome.UNCHANGED
        else:
            comparison: Comparison = {"after": snapshot}
            if change and prior is not None:
                comparison["before"] = prior
            task = enqueue_task(watch.owner_id, watch.tenant_id, watch.instruction, snapshot_versions(snapshot))
            db.session.flush()
            run.task_id = task.id
            run.comparison = comparison
            run.outcome = Outcome.OBSERVED
        db.session.add(run)

        if not change or snapshot is None:
            watch.prior_snapshot = None
        elif snapshot != prior:
            watch.prior_snapshot = snapshot

        watch.last_checked_at = observed_at
        watch.last_outcome = run.outcome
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
