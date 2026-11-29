"""Bind retries of a watch confirmation to the original watch."""

import sqlalchemy as sa
from alembic import op

revision = "0014_watch_confirmation"
down_revision = "0013_weekly_watch_retry"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("watches", sa.Column("confirmation_key", sa.String(36)))
    op.create_index(
        "uq_watches_confirmation", "watches", ["owner_id", "tenant_id", "confirmation_key"], unique=True,
    )


def downgrade():
    op.drop_index("uq_watches_confirmation", table_name="watches")
    op.drop_column("watches", "confirmation_key")
