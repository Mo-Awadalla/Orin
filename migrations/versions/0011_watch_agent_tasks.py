"""Link watch observations to resumable agent tasks."""
import sqlalchemy as sa
from alembic import op

revision = "0011_watch_agent_tasks"
down_revision = "0010_agent_tasks"
branch_labels = None
depends_on = None

_LEGACY_OUTCOMES = "'baseline', 'unchanged', 'quiet', 'report', 'question', 'incomplete', 'failed'"
_OBSERVATION_OUTCOMES = _LEGACY_OUTCOMES + ", 'observed'"


def _replace_outcome_checks(outcomes):
    op.drop_constraint("ck_watches_outcome", "watches", type_="check")
    op.drop_constraint("ck_watch_runs_outcome", "watch_runs", type_="check")
    op.create_check_constraint("ck_watches_outcome", "watches", f"last_outcome IN ({outcomes})")
    op.create_check_constraint("ck_watch_runs_outcome", "watch_runs", f"outcome IN ({outcomes})")


def upgrade():
    op.add_column("watches", sa.Column("weekly_retry_slot", sa.DateTime(timezone=True)))
    # The old claim did not advance the schedule or baseline until publication.
    op.execute("""
        UPDATE watches SET next_due_at = LEAST(watches.next_due_at, pending.scheduled_for)
        FROM (
            SELECT watch_id, min(scheduled_for) AS scheduled_for
            FROM watch_runs WHERE outcome IS NULL GROUP BY watch_id
        ) AS pending
        WHERE watches.id = pending.watch_id AND watches.revoked_at IS NULL
    """)
    # A legacy weekly retry kept the slot as next_due_at and used the lease as its backoff deadline.
    op.execute("""
        UPDATE watches w SET weekly_retry_slot = run.scheduled_for,
            next_due_at = CASE WHEN run.attempts = 1 THEN run.lease_expires_at ELSE w.next_due_at END
        FROM watch_runs run
        WHERE run.watch_id = w.id AND run.scheduled_for = w.next_due_at
          AND w.revoked_at IS NULL AND w.trigger->>'kind' = 'weekly' AND run.outcome IS NULL
          AND (
              run.attempts > 1 OR (
                  w.last_outcome IN ('failed', 'incomplete') AND w.last_checked_at >= run.scheduled_for
                  AND run.lease_expires_at = w.last_checked_at + interval '1 minute'
              )
          )
    """)
    op.execute("DELETE FROM watch_runs WHERE outcome IS NULL")
    op.drop_constraint("ck_watch_runs_lease", "watch_runs", type_="check")
    op.drop_column("watch_runs", "lease_token")
    op.drop_column("watch_runs", "lease_expires_at")
    op.drop_column("watch_runs", "attempts")
    op.alter_column("watch_runs", "finished_at", nullable=False)
    op.alter_column("watch_runs", "outcome", nullable=False)
    _replace_outcome_checks(_OBSERVATION_OUTCOMES)

    op.add_column("watch_runs", sa.Column("task_id", sa.String(32)))
    op.add_column("watch_runs", sa.Column("comparison", sa.JSON(none_as_null=True)))
    op.add_column("watch_runs", sa.Column("superseded", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_foreign_key("fk_watch_runs_task_id", "watch_runs", "agent_tasks", ["task_id"], ["id"], ondelete="CASCADE")
    op.create_unique_constraint("uq_watch_runs_task_id", "watch_runs", ["task_id"])
    op.create_check_constraint(
        "ck_watch_runs_task", "watch_runs",
        "(outcome = 'observed') = (task_id IS NOT NULL) AND (task_id IS NOT NULL OR comparison IS NULL)",
    )
    op.add_column("watches", sa.Column("pending_run_id", sa.Integer()))
    op.create_foreign_key(
        "fk_watches_pending_run", "watches", "watch_runs", ["pending_run_id"], ["id"], ondelete="SET NULL",
    )


def downgrade():
    inspector = sa.inspect(op.get_bind())
    watch_columns = {column["name"] for column in inspector.get_columns("watches")}
    run_columns = {column["name"] for column in inspector.get_columns("watch_runs")}
    if "pending_run_id" in watch_columns:
        op.drop_constraint("fk_watches_pending_run", "watches", type_="foreignkey")
        op.drop_column("watches", "pending_run_id")
    # Do not let the old agent treat an unlinked watch task as a direct request.
    op.execute("""
        UPDATE agent_tasks SET state = 'blocked', outcome = 'source_access_changed',
            lease_token = NULL, lease_expires_at = NULL, turns = '[]', result = NULL
        WHERE id IN (SELECT task_id FROM watch_runs WHERE task_id IS NOT NULL)
    """)
    op.execute("DELETE FROM watch_runs WHERE task_id IS NOT NULL")
    op.execute("UPDATE watches SET last_outcome = NULL WHERE last_outcome = 'observed'")
    op.drop_constraint("ck_watch_runs_task", "watch_runs", type_="check")
    op.drop_constraint("uq_watch_runs_task_id", "watch_runs", type_="unique")
    op.drop_constraint("fk_watch_runs_task_id", "watch_runs", type_="foreignkey")
    if "superseded" in run_columns:
        op.drop_column("watch_runs", "superseded")
    op.drop_column("watch_runs", "comparison")
    op.drop_column("watch_runs", "task_id")
    _replace_outcome_checks(_LEGACY_OUTCOMES)

    op.alter_column("watch_runs", "finished_at", nullable=True)
    op.alter_column("watch_runs", "outcome", nullable=True)
    op.add_column("watch_runs", sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"))
    op.alter_column("watch_runs", "attempts", server_default=None)
    op.add_column("watch_runs", sa.Column("lease_token", sa.String(32)))
    op.add_column("watch_runs", sa.Column("lease_expires_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_watch_runs_lease", "watch_runs",
        "(outcome IS NULL AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL AND finished_at IS NULL) "
        "OR (outcome IS NOT NULL AND lease_token IS NULL AND lease_expires_at IS NULL AND finished_at IS NOT NULL)",
    )
    if "weekly_retry_slot" in watch_columns:
        op.execute("""
            INSERT INTO watch_runs (watch_id, scheduled_for, attempts, lease_token, lease_expires_at)
            SELECT id, weekly_retry_slot,
                   CASE WHEN last_outcome IN ('failed', 'incomplete')
                          AND next_due_at = last_checked_at + interval '1 minute' THEN 1 ELSE 2 END,
                   md5('watch-retry:' || id), next_due_at
            FROM watches
            WHERE weekly_retry_slot IS NOT NULL AND revoked_at IS NULL
        """)
        op.execute("""
            UPDATE watches SET next_due_at = weekly_retry_slot
            WHERE weekly_retry_slot IS NOT NULL AND revoked_at IS NULL
        """)
        op.drop_column("watches", "weekly_retry_slot")
