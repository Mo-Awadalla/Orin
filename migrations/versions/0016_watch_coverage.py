"""Record the most recent source coverage and full check time."""

import sqlalchemy as sa
from alembic import op

revision = "0016_watch_coverage"
down_revision = "0015_private_watch_briefs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("watches", sa.Column("coverage", sa.JSON(none_as_null=True)))
    op.add_column("watches", sa.Column("last_full_coverage_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("watches", "last_full_coverage_at")
    op.drop_column("watches", "coverage")
