"""Bind watches to their confirmed report format."""

import sqlalchemy as sa
from alembic import op

revision = "0017_watch_report_mode"
down_revision = "0016_watch_coverage"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("watches", sa.Column("report_mode", sa.String(10), nullable=False, server_default="summary"))
    op.create_check_constraint(
        "ck_watches_report_mode", "watches",
        "report_mode = 'summary' OR (report_mode = 'open_items' AND brief_mode = 'none' "
        "AND COALESCE(trigger ->> 'kind', '') = 'weekly')",
    )


def downgrade():
    # An older worker cannot honor an active watch's confirmed output restriction.
    op.create_check_constraint(
        "revoke_open_items_watches_before_downgrade", "watches", "report_mode = 'summary' OR revoked_at IS NOT NULL",
    )
    op.drop_constraint("revoke_open_items_watches_before_downgrade", "watches", type_="check")
    op.drop_constraint("ck_watches_report_mode", "watches", type_="check")
    op.drop_column("watches", "report_mode")
