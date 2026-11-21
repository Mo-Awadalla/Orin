"""Add owner-confirmed watches and durable watch runs."""
from alembic import op
import sqlalchemy as sa


revision = "0009_watches"
down_revision = "0008_rq_job_ids"
branch_labels = None
depends_on = None

_OUTCOMES = "'baseline', 'unchanged', 'quiet', 'report', 'question', 'incomplete', 'failed'"


def upgrade():
    op.create_table(
        "watches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("instruction", sa.String(2000), nullable=False),
        sa.Column("source_document_ids", sa.JSON(), nullable=False),
        sa.Column("trigger", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("prior_snapshot", sa.JSON(none_as_null=True)),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        sa.Column("last_outcome", sa.String(10)),
        sa.CheckConstraint(f"last_outcome IN ({_OUTCOMES})", name="ck_watches_outcome"),
    )
    op.create_index("ix_watches_owner_tenant", "watches", ["owner_id", "tenant_id"])
    op.create_index("ix_watches_due", "watches", ["next_due_at", "id"], postgresql_where=sa.text("revoked_at IS NULL"))
    op.create_table(
        "watch_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("watch_id", sa.Integer(), sa.ForeignKey("watches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.String(32)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("outcome", sa.String(10)),
        sa.Column("report", sa.String(4000)),
        sa.Column("citations", sa.JSON(none_as_null=True)),
        sa.UniqueConstraint("watch_id", "scheduled_for", name="uq_watch_runs_scheduled"),
        sa.CheckConstraint(f"outcome IN ({_OUTCOMES})", name="ck_watch_runs_outcome"),
        sa.CheckConstraint(
            "(outcome IS NULL AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL AND finished_at IS NULL) "
            "OR (outcome IS NOT NULL AND lease_token IS NULL AND lease_expires_at IS NULL AND finished_at IS NOT NULL)",
            name="ck_watch_runs_lease",
        ),
        sa.CheckConstraint(
            "(outcome IS NOT NULL AND outcome IN ('report', 'question') AND report IS NOT NULL AND citations IS NOT NULL) "
            "OR ((outcome IS NULL OR outcome NOT IN ('report', 'question')) AND report IS NULL AND citations IS NULL)",
            name="ck_watch_runs_report",
        ),
    )


def downgrade():
    op.drop_table("watch_runs")
    op.drop_index("ix_watches_due", table_name="watches")
    op.drop_index("ix_watches_owner_tenant", table_name="watches")
    op.drop_table("watches")
