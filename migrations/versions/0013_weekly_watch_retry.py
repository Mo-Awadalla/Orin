"""Persist the deadline and spent retry marker for weekly agent tasks."""
import sqlalchemy as sa
from alembic import op

revision = "0013_weekly_watch_retry"
down_revision = "0012_watch_source_revisions"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("agent_tasks", sa.Column("weekly_retry_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("agent_tasks", "weekly_retry_at")
