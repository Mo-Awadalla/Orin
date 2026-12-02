"""Persist explicit matter-bound recurring meeting enrollments."""

import sqlalchemy as sa
from alembic import op

revision = "0021_meeting_enrollments"
down_revision = "0020_matter_handoffs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "meeting_enrollments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("calendar_uid_sha256", sa.String(64), nullable=False),
        sa.Column("matter_id", sa.Integer(), nullable=False),
        sa.Column("grant_id", sa.Integer(), nullable=False),
        sa.Column("selection_start", sa.DateTime(timezone=True)),
        sa.Column("confirmation_key", sa.String(36), nullable=False),
        sa.Column("definition_sha256", sa.String(64), nullable=False),
        sa.Column("schedule_fingerprint", sa.String(64), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ("grant_id", "matter_id", "owner_id"),
            ("matter_grants.id", "matter_grants.matter_id", "matter_grants.user_id"),
            name="fk_meeting_enrollments_grant",
        ),
        sa.UniqueConstraint("id", "owner_id", "tenant_id", name="uq_meeting_enrollments_identity"),
        sa.UniqueConstraint("owner_id", "tenant_id", "confirmation_key", name="uq_meeting_enrollments_confirmation"),
        sa.UniqueConstraint("owner_id", "tenant_id", "definition_sha256", name="uq_meeting_enrollments_definition"),
    )
    op.create_index(
        "ix_meeting_enrollments_active_uid", "meeting_enrollments", ["owner_id", "tenant_id", "calendar_uid_sha256"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.add_column("watches", sa.Column("meeting_enrollment_id", sa.Integer()))
    op.create_foreign_key(
        "fk_watches_meeting_enrollment", "watches", "meeting_enrollments",
        ["meeting_enrollment_id", "owner_id", "tenant_id"], ["id", "owner_id", "tenant_id"],
    )
    op.create_index("ix_watches_meeting_enrollment", "watches", ["meeting_enrollment_id", "id"])


def downgrade():
    op.execute("LOCK TABLE watches, meeting_enrollments IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM meeting_enrollments) THEN
                RAISE EXCEPTION 'Cannot downgrade while meeting enrollments exist'
                    USING HINT = 'Use a compatible release or restore a pre-enrollment backup.';
            END IF;
        END;
        $$
    """)
    op.drop_index("ix_watches_meeting_enrollment", table_name="watches")
    op.drop_constraint("fk_watches_meeting_enrollment", "watches", type_="foreignkey")
    op.drop_column("watches", "meeting_enrollment_id")
    op.drop_table("meeting_enrollments")
