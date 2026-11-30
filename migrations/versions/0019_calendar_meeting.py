"""Deduplicate imported meeting watches and allow expired schedules."""

import sqlalchemy as sa
from alembic import op

revision = "0019_calendar_meeting"
down_revision = "0018_watch_resolutions"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("watches", "next_due_at", existing_type=sa.DateTime(timezone=True), nullable=True)
    op.execute("""
        CREATE UNIQUE INDEX uq_watches_meeting_uid
        ON watches (owner_id, tenant_id, (trigger ->> 'uid_sha256'))
        WHERE trigger ->> 'kind' = 'meeting' AND revoked_at IS NULL
    """)


def downgrade():
    op.execute("LOCK TABLE watches IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM watches WHERE trigger ->> 'kind' = 'meeting') THEN
                RAISE EXCEPTION 'Cannot downgrade while meeting watches exist'
                    USING HINT = 'Use a compatible release or restore a pre-calendar backup.';
            END IF;
        END;
        $$
    """)
    op.drop_index("uq_watches_meeting_uid", table_name="watches")
    op.alter_column("watches", "next_due_at", existing_type=sa.DateTime(timezone=True), nullable=False)
