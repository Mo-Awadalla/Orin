"""Remember owner-resolved excerpts for one watch evidence revision."""

import sqlalchemy as sa
from alembic import op

revision = "0018_watch_resolutions"
down_revision = "0017_watch_report_mode"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "watch_resolutions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("watch_id", sa.Integer(), sa.ForeignKey("watches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_digest", sa.String(64), nullable=False),
        sa.Column("document_id", sa.Integer(), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("quote_digest", sa.String(64), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("watch_id", "revision_digest", "document_id", "quote_digest", name="uq_watch_resolution"),
    )


def downgrade():
    op.execute("LOCK TABLE watch_resolutions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM watch_resolutions) THEN
                RAISE EXCEPTION 'Revoke watches with remembered resolutions before downgrading';
            END IF;
        END;
        $$
    """)
    op.drop_table("watch_resolutions")
