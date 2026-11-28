"""Track watch evidence revisions across document restores."""
import sqlalchemy as sa
from alembic import op

revision = "0012_watch_source_revisions"
down_revision = "0011_watch_agent_tasks"
branch_labels = None
depends_on = None


_WATCH_FIELDS = (
    "tenant_id", "status", "scan_status", "original_name", "extracted_text", "review_notes", "document_type",
    "vendor", "effective_date", "expiration_date", "renewal_date", "review_date", "termination_date",
    "retention_category", "execution_status", "review_status",
)


def upgrade():
    op.add_column("documents", sa.Column("watch_revision", sa.BigInteger(), nullable=False, server_default="0"))
    op.add_column("watch_runs", sa.Column("source_revisions", sa.JSON(none_as_null=True)))
    op.add_column("watches", sa.Column("prior_source_revisions", sa.JSON(none_as_null=True)))
    inspector = sa.inspect(op.get_bind())
    watch_columns = {column["name"] for column in inspector.get_columns("watches")}
    if "pending_run_id" not in watch_columns:
        op.add_column("watches", sa.Column("pending_run_id", sa.Integer()))
        op.create_foreign_key(
            "fk_watches_pending_run", "watches", "watch_runs", ["pending_run_id"], ["id"], ondelete="SET NULL",
        )
    run_columns = {column["name"] for column in inspector.get_columns("watch_runs")}
    if "superseded" not in run_columns:
        op.add_column("watch_runs", sa.Column("superseded", sa.Boolean(), nullable=False, server_default=sa.false()))
    columns = ", ".join(_WATCH_FIELDS)
    new = ", ".join(f"NEW.{field}" for field in _WATCH_FIELDS)
    old = ", ".join(f"OLD.{field}" for field in _WATCH_FIELDS)
    op.execute("""
        CREATE FUNCTION increment_watch_revision() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.watch_revision := OLD.watch_revision + 1;
            RETURN NEW;
        END;
        $$
    """)
    op.execute(f"""
        CREATE TRIGGER documents_watch_revision BEFORE UPDATE OF {columns} ON documents
        FOR EACH ROW WHEN (ROW({new}) IS DISTINCT FROM ROW({old})) EXECUTE FUNCTION increment_watch_revision()
    """)
    op.execute("""
        WITH completed AS (
            SELECT DISTINCT ON (wr.watch_id)
                wr.watch_id, wr.scheduled_for, wr.comparison->'after' AS after_snapshot
            FROM watch_runs wr
            JOIN agent_tasks task ON task.id = wr.task_id
            WHERE task.state = 'completed' AND task.outcome IN ('finished', 'quiet')
              AND CAST(wr.comparison AS jsonb) ? 'before'
            ORDER BY wr.watch_id, wr.scheduled_for DESC
        ), unresolved AS (
            SELECT DISTINCT ON (wr.watch_id)
                wr.watch_id, wr.scheduled_for, wr.comparison->'before' AS before_snapshot
            FROM watch_runs wr
            JOIN agent_tasks task ON task.id = wr.task_id
            LEFT JOIN completed ON completed.watch_id = wr.watch_id
            WHERE wr.superseded = false AND task.state IN ('queued', 'running', 'waiting', 'failed')
              AND CAST(wr.comparison AS jsonb) ? 'before'
              AND (completed.scheduled_for IS NULL OR wr.scheduled_for > completed.scheduled_for)
            ORDER BY wr.watch_id, wr.scheduled_for
        ), baselines AS (
            SELECT COALESCE(unresolved.watch_id, completed.watch_id) AS watch_id,
                COALESCE(unresolved.before_snapshot, completed.after_snapshot) AS snapshot
            FROM completed FULL OUTER JOIN unresolved ON unresolved.watch_id = completed.watch_id
        )
        UPDATE watches SET prior_snapshot = baselines.snapshot
        FROM baselines
        WHERE watches.id = baselines.watch_id AND watches.prior_snapshot IS NOT NULL
    """)
    op.execute("""
        UPDATE watches w SET prior_source_revisions = (
            SELECT json_object_agg(ids.document_id, d.watch_revision)
            FROM json_array_elements_text(w.source_document_ids) AS ids(document_id)
            JOIN documents d ON d.id = ids.document_id::integer AND d.tenant_id = w.tenant_id
        )
        WHERE w.prior_snapshot IS NOT NULL
    """)
    op.execute("""
        UPDATE watch_runs wr SET source_revisions = (
            SELECT json_object_agg(ids.document_id, d.watch_revision)
            FROM watches w
            CROSS JOIN LATERAL json_array_elements_text(w.source_document_ids) AS ids(document_id)
            JOIN documents d ON d.id = ids.document_id::integer AND d.tenant_id = w.tenant_id
            WHERE w.id = wr.watch_id
        )
        WHERE wr.task_id IS NOT NULL
    """)
    op.execute("""
        UPDATE watch_runs SET superseded = true
        WHERE task_id IS NOT NULL OR (task_id IS NULL AND outcome IN ('report', 'question'))
    """)
    op.execute("UPDATE watches SET pending_run_id = NULL")
    op.execute("""
        WITH completed AS (
            SELECT DISTINCT ON (wr.watch_id) wr.watch_id, wr.scheduled_for
            FROM watch_runs wr
            JOIN agent_tasks task ON task.id = wr.task_id
            WHERE task.state = 'completed' AND task.outcome IN ('finished', 'quiet')
            ORDER BY wr.watch_id, wr.scheduled_for DESC
        ), failed AS (
            SELECT DISTINCT ON (wr.watch_id) wr.watch_id, wr.id
            FROM watch_runs wr
            JOIN agent_tasks task ON task.id = wr.task_id
            LEFT JOIN completed ON completed.watch_id = wr.watch_id
            WHERE task.state = 'failed'
              AND CAST(wr.comparison AS jsonb) ? 'before'
              AND (completed.scheduled_for IS NULL OR wr.scheduled_for > completed.scheduled_for)
            ORDER BY wr.watch_id, wr.scheduled_for DESC
        )
        UPDATE watches w SET pending_run_id = failed.id
        FROM failed WHERE w.id = failed.watch_id AND w.trigger->>'kind' = 'on_change'
    """)


def downgrade():
    op.execute("""
        UPDATE watch_runs SET superseded = true WHERE task_id IS NOT NULL
    """)
    op.execute("""
        UPDATE agent_tasks SET state = 'blocked', outcome = 'source_access_changed',
            lease_token = NULL, lease_expires_at = NULL, turns = '[]', result = NULL
        WHERE id IN (
            SELECT task_id FROM watch_runs
            WHERE task_id IS NOT NULL
        ) AND state IN ('queued', 'running', 'waiting')
    """)
    op.execute("UPDATE watches SET pending_run_id = NULL, prior_snapshot = NULL, prior_source_revisions = NULL")
    op.drop_column("watches", "prior_source_revisions")
    op.drop_column("watch_runs", "source_revisions")
    op.execute("DROP TRIGGER documents_watch_revision ON documents")
    op.execute("DROP FUNCTION increment_watch_revision()")
    op.drop_column("documents", "watch_revision")
