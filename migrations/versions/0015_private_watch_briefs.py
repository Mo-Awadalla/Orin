"""Record private brief proposals and their application receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0015_private_watch_briefs"
down_revision = "0014_watch_confirmation"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("watches", sa.Column("brief_mode", sa.String(8), nullable=False, server_default="none"))
    op.create_check_constraint("ck_watches_brief_mode", "watches", "brief_mode IN ('none', 'propose', 'standing')")
    op.add_column("watch_runs", sa.Column("brief_base_revision", sa.Integer()))
    op.create_table(
        "brief_actions",
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("watch_runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("revision", sa.Integer()),
        sa.Column("authority", sa.String(8)),
        sa.Column("applied_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "(revision IS NULL AND authority IS NULL AND applied_at IS NULL) OR "
            "(revision IS NOT NULL AND revision > 0 AND authority IS NOT NULL AND "
            "authority IN ('one_time', 'standing') AND applied_at IS NOT NULL)",
            name="ck_brief_actions_receipt",
        ),
    )


def downgrade():
    op.drop_table("brief_actions")
    op.drop_column("watch_runs", "brief_base_revision")
    op.drop_constraint("ck_watches_brief_mode", "watches", type_="check")
    op.drop_column("watches", "brief_mode")
