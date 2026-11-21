"""Add resumable agent tasks.

Revision ID: 0009_agent_tasks
Revises: 0008_rq_job_ids
"""
import sqlalchemy as sa
from alembic import op


revision = "0009_agent_tasks"
down_revision = "0008_rq_job_ids"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "agent_tasks",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("source_versions", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("model_calls", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.String(32)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("turns", sa.JSON(), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON()),
        sa.Column("outcome", sa.String(32)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'waiting', 'completed', 'blocked', 'failed')",
            name="ck_agent_tasks_state",
        ),
        sa.CheckConstraint("model_calls >= 0", name="ck_agent_tasks_model_calls"),
        sa.CheckConstraint(
            "(state = 'running' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
            "(state != 'running' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_agent_tasks_lease",
        ),
    )
    op.create_index("ix_agent_tasks_claim", "agent_tasks", ["state", "lease_expires_at"])


def downgrade():
    op.drop_index("ix_agent_tasks_claim", table_name="agent_tasks")
    op.drop_table("agent_tasks")
