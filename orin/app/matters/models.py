from collections.abc import Callable

from sqlalchemy import inspect

from ..extensions import db


class Matter(db.Model):
    __tablename__ = "matters"
    __table_args__ = (db.UniqueConstraint("tenant_id", "name", name="uq_matters_tenant_name"),)

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id"), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    source_access_revisions = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=db.func.now())


class MatterGrant(db.Model):
    __tablename__ = "matter_grants"
    __table_args__ = (
        db.UniqueConstraint("id", "matter_id", "user_id", name="uq_matter_grants_identity"),
        db.Index(
            "uq_matter_grants_active", "matter_id", "user_id", unique=True,
            postgresql_where=db.text("revoked_at IS NULL"), sqlite_where=db.text("revoked_at IS NULL"),
        ),
        db.Index(
            "ix_matter_grants_active_user", "user_id",
            postgresql_where=db.text("revoked_at IS NULL"), sqlite_where=db.text("revoked_at IS NULL"),
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    matter_id = db.Column(db.Integer, db.ForeignKey("matters.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    granted_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    granted_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=db.func.now())
    revoked_at = db.Column(db.DateTime(timezone=True))


class MatterGrantConfirmation(db.Model):
    __tablename__ = "matter_grant_confirmations"

    matter_id = db.Column(db.Integer, db.ForeignKey("matters.id"), primary_key=True)
    key = db.Column(db.String(36), primary_key=True)
    grant_id = db.Column(db.Integer, db.ForeignKey("matter_grants.id"), nullable=False)


class Handoff(db.Model):
    __tablename__ = "handoffs"
    __table_args__ = (
        db.UniqueConstraint("watch_run_id", "matter_id", "recipient_id", name="uq_handoffs_delivery"),
        db.CheckConstraint("owner_id <> recipient_id", name="ck_handoffs_distinct_users"),
        db.ForeignKeyConstraint(
            ("owner_grant_id", "matter_id", "owner_id"),
            ("matter_grants.id", "matter_grants.matter_id", "matter_grants.user_id"),
            name="fk_handoffs_owner_grant",
        ),
        db.ForeignKeyConstraint(
            ("recipient_grant_id", "matter_id", "recipient_id"),
            ("matter_grants.id", "matter_grants.matter_id", "matter_grants.user_id"),
            name="fk_handoffs_recipient_grant",
        ),
        db.Index("ix_handoffs_owner", "owner_id", "id"),
        db.Index("ix_handoffs_recipient", "recipient_id", "id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    watch_run_id = db.Column(db.Integer, db.ForeignKey("watch_runs.id"), nullable=False)
    matter_id = db.Column(db.Integer, db.ForeignKey("matters.id"), nullable=False)
    owner_grant_id = db.Column(db.Integer, nullable=False)
    recipient_grant_id = db.Column(db.Integer, nullable=False)
    owner_id = db.Column(db.Integer, nullable=False)
    recipient_id = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=db.func.now())
    revoked_at = db.Column(db.DateTime(timezone=True))


def create_matter_grant_trigger_v1(execute: Callable[[str], object]) -> None:
    execute("""
        CREATE OR REPLACE FUNCTION revoke_user_matter_grants() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            UPDATE matter_grants SET revoked_at = clock_timestamp()
            WHERE user_id = OLD.id AND revoked_at IS NULL;
            RETURN NEW;
        END;
        $$
    """)
    execute("DROP TRIGGER IF EXISTS users_revoke_matter_grants ON users")
    execute("""
        CREATE TRIGGER users_revoke_matter_grants AFTER UPDATE OF tenant_id, is_active ON users
        FOR EACH ROW WHEN (OLD.tenant_id IS DISTINCT FROM NEW.tenant_id OR (OLD.is_active AND NOT NEW.is_active))
        EXECUTE FUNCTION revoke_user_matter_grants()
    """)


def install_matter_grant_trigger(engine) -> None:
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as connection:
        inspector = inspect(connection)
        if inspector.has_table("users") and inspector.has_table("matter_grants"):
            create_matter_grant_trigger_v1(connection.exec_driver_sql)
