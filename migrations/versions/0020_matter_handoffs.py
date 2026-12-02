"""Create matter grants and private handoff receipts."""

import sqlalchemy as sa
from alembic import op

from orin.app.matters.models import create_matter_grant_trigger_v1

revision = "0020_matter_handoffs"
down_revision = "0019_calendar_meeting"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "matters",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("source_access_revisions", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "name", name="uq_matters_tenant_name"),
    )
    op.create_table(
        "matter_grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("matter_id", sa.Integer(), sa.ForeignKey("matters.id"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("granted_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("id", "matter_id", "user_id", name="uq_matter_grants_identity"),
    )
    op.create_index(
        "uq_matter_grants_active", "matter_grants", ["matter_id", "user_id"],
        unique=True, postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index(
        "ix_matter_grants_active_user", "matter_grants", ["user_id"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "matter_grant_confirmations",
        sa.Column("matter_id", sa.Integer(), sa.ForeignKey("matters.id"), primary_key=True),
        sa.Column("key", sa.String(36), primary_key=True),
        sa.Column("grant_id", sa.Integer(), sa.ForeignKey("matter_grants.id"), nullable=False),
    )
    op.create_table(
        "handoffs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("watch_run_id", sa.Integer(), sa.ForeignKey("watch_runs.id"), nullable=False),
        sa.Column("matter_id", sa.Integer(), sa.ForeignKey("matters.id"), nullable=False),
        sa.Column("owner_grant_id", sa.Integer(), nullable=False),
        sa.Column("recipient_grant_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("recipient_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("watch_run_id", "matter_id", "recipient_id", name="uq_handoffs_delivery"),
        sa.CheckConstraint("owner_id <> recipient_id", name="ck_handoffs_distinct_users"),
        sa.ForeignKeyConstraint(
            ("owner_grant_id", "matter_id", "owner_id"),
            ("matter_grants.id", "matter_grants.matter_id", "matter_grants.user_id"),
            name="fk_handoffs_owner_grant",
        ),
        sa.ForeignKeyConstraint(
            ("recipient_grant_id", "matter_id", "recipient_id"),
            ("matter_grants.id", "matter_grants.matter_id", "matter_grants.user_id"),
            name="fk_handoffs_recipient_grant",
        ),
    )
    op.create_index("ix_handoffs_owner", "handoffs", ["owner_id", "id"])
    op.create_index("ix_handoffs_recipient", "handoffs", ["recipient_id", "id"])
    create_matter_grant_trigger_v1(op.execute)


def downgrade():
    op.execute("LOCK TABLE users, matters IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM matters) THEN
                RAISE EXCEPTION 'Cannot downgrade while matters exist'
                    USING HINT = 'Use a compatible release or restore a pre-handoff backup.';
            END IF;
        END;
        $$
    """)
    op.execute("DROP TRIGGER users_revoke_matter_grants ON users")
    op.execute("DROP FUNCTION revoke_user_matter_grants()")
    op.drop_table("handoffs")
    op.drop_table("matter_grant_confirmations")
    op.drop_table("matter_grants")
    op.drop_table("matters")
