from enum import StrEnum

from ..extensions import db


class BriefMode(StrEnum):
    NONE = "none"
    PROPOSE = "propose"
    STANDING = "standing"


class ReportMode(StrEnum):
    SUMMARY = "summary"
    OPEN_ITEMS = "open_items"


class Outcome(StrEnum):
    BASELINE = "baseline"
    UNCHANGED = "unchanged"
    OBSERVED = "observed"
    QUIET = "quiet"
    REPORT = "report"
    QUESTION = "question"
    INCOMPLETE = "incomplete"
    FAILED = "failed"


class MeetingEnrollment(db.Model):
    __tablename__ = "meeting_enrollments"
    __table_args__ = (
        db.ForeignKeyConstraint(
            ("grant_id", "matter_id", "owner_id"),
            ("matter_grants.id", "matter_grants.matter_id", "matter_grants.user_id"),
            name="fk_meeting_enrollments_grant",
        ),
        db.UniqueConstraint("id", "owner_id", "tenant_id", name="uq_meeting_enrollments_identity"),
        db.UniqueConstraint("owner_id", "tenant_id", "confirmation_key", name="uq_meeting_enrollments_confirmation"),
        db.UniqueConstraint("owner_id", "tenant_id", "definition_sha256", name="uq_meeting_enrollments_definition"),
        db.Index(
            "ix_meeting_enrollments_active_uid", "owner_id", "tenant_id", "calendar_uid_sha256",
            postgresql_where=db.text("revoked_at IS NULL"), sqlite_where=db.text("revoked_at IS NULL"),
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id"), nullable=False)
    calendar_uid_sha256 = db.Column(db.String(64), nullable=False)
    matter_id = db.Column(db.Integer, nullable=False)
    grant_id = db.Column(db.Integer, nullable=False)
    selection_start = db.Column(db.DateTime(timezone=True))
    confirmation_key = db.Column(db.String(36), nullable=False)
    definition_sha256 = db.Column(db.String(64), nullable=False)
    schedule_fingerprint = db.Column(db.String(64), nullable=False)
    revoked_at = db.Column(db.DateTime(timezone=True))


class Watch(db.Model):
    __tablename__ = "watches"
    __table_args__ = (
        db.ForeignKeyConstraint(
            ("meeting_enrollment_id", "owner_id", "tenant_id"),
            ("meeting_enrollments.id", "meeting_enrollments.owner_id", "meeting_enrollments.tenant_id"),
            name="fk_watches_meeting_enrollment",
        ),
        db.Index("ix_watches_meeting_enrollment", "meeting_enrollment_id", "id"),
        db.Index("ix_watches_owner_tenant", "owner_id", "tenant_id"),
        db.Index("uq_watches_confirmation", "owner_id", "tenant_id", "confirmation_key", unique=True),
        db.Index(
            "uq_watches_meeting_uid", "owner_id", "tenant_id", db.text("(trigger ->> 'uid_sha256')"),
            unique=True, postgresql_where=db.text("trigger ->> 'kind' = 'meeting' AND revoked_at IS NULL"),
            sqlite_where=db.text("trigger ->> 'kind' = 'meeting' AND revoked_at IS NULL"),
        ),
        db.CheckConstraint("brief_mode IN ('none', 'propose', 'standing')", name="ck_watches_brief_mode"),
        db.CheckConstraint(
            "report_mode = 'summary' OR (report_mode = 'open_items' AND brief_mode = 'none' "
            "AND COALESCE(trigger ->> 'kind', '') = 'weekly')", name="ck_watches_report_mode",
        ),
        db.Index("ix_watches_due", "next_due_at", "id", postgresql_where=db.text("revoked_at IS NULL")),
    )

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id"), nullable=False)
    confirmation_key = db.Column(db.String(36))
    meeting_enrollment_id = db.Column(db.Integer)
    brief_mode = db.Column(db.String(8), nullable=False, server_default="none")
    report_mode = db.Column(db.String(10), nullable=False, server_default="summary")
    instruction = db.Column(db.String(2000), nullable=False)
    source_document_ids = db.Column(db.JSON, nullable=False)
    trigger = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)
    next_due_at = db.Column(db.DateTime(timezone=True))
    revoked_at = db.Column(db.DateTime(timezone=True))
    prior_snapshot = db.Column(db.JSON(none_as_null=True))
    pending_run_id = db.Column(db.Integer, db.ForeignKey(
        "watch_runs.id", name="fk_watches_pending_run", ondelete="SET NULL", use_alter=True,
    ))
    source_access_revisions = db.Column(db.JSON(none_as_null=True))
    weekly_retry_slot = db.Column(db.DateTime(timezone=True))
    last_checked_at = db.Column(db.DateTime(timezone=True))
    last_full_coverage_at = db.Column(db.DateTime(timezone=True))
    coverage = db.Column(db.JSON(none_as_null=True))
    last_outcome = db.Column(db.Enum(
        Outcome, values_callable=lambda outcomes: [outcome.value for outcome in outcomes],
        native_enum=False, create_constraint=True, name="ck_watches_outcome", length=10,
    ))


class WatchRun(db.Model):
    __tablename__ = "watch_runs"
    __table_args__ = (
        db.UniqueConstraint("watch_id", "scheduled_for", name="uq_watch_runs_scheduled"),
        db.UniqueConstraint("task_id", name="uq_watch_runs_task_id"),
        db.CheckConstraint(
            "(outcome = 'observed') = (task_id IS NOT NULL) AND (task_id IS NOT NULL OR comparison IS NULL)",
            name="ck_watch_runs_task",
        ),
        db.CheckConstraint(
            "(outcome IS NOT NULL AND outcome IN ('report', 'question') "
            "AND report IS NOT NULL AND citations IS NOT NULL) "
            "OR ((outcome IS NULL OR outcome NOT IN ('report', 'question')) AND report IS NULL AND citations IS NULL)",
            name="ck_watch_runs_report",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    watch_id = db.Column(db.Integer, db.ForeignKey("watches.id", ondelete="CASCADE"), nullable=False)
    scheduled_for = db.Column(db.DateTime(timezone=True), nullable=False)
    task_id = db.Column(
        db.String(32), db.ForeignKey("agent_tasks.id", name="fk_watch_runs_task_id", ondelete="CASCADE"),
    )
    comparison = db.Column(db.JSON(none_as_null=True))
    source_revisions = db.Column(db.JSON(none_as_null=True))
    brief_base_revision = db.Column(db.Integer)
    superseded = db.Column(db.Boolean, nullable=False, server_default=db.false())
    finished_at = db.Column(db.DateTime(timezone=True), nullable=False)
    outcome = db.Column(db.Enum(
        Outcome, values_callable=lambda outcomes: [outcome.value for outcome in outcomes],
        native_enum=False, create_constraint=True, name="ck_watch_runs_outcome", length=10,
    ), nullable=False)
    report = db.Column(db.String(4000))
    citations = db.Column(db.JSON(none_as_null=True))


class BriefAction(db.Model):
    __tablename__ = "brief_actions"
    __table_args__ = (
        db.CheckConstraint(
            "(revision IS NULL AND authority IS NULL AND applied_at IS NULL) OR "
            "(revision IS NOT NULL AND revision > 0 AND authority IS NOT NULL AND "
            "authority IN ('one_time', 'standing') AND applied_at IS NOT NULL)",
            name="ck_brief_actions_receipt",
        ),
    )

    run_id = db.Column(db.Integer, db.ForeignKey("watch_runs.id", ondelete="CASCADE"), primary_key=True)
    revision = db.Column(db.Integer)
    authority = db.Column(db.String(8))
    applied_at = db.Column(db.DateTime(timezone=True))


class WatchResolution(db.Model):
    __tablename__ = "watch_resolutions"
    __table_args__ = (
        db.UniqueConstraint("watch_id", "revision_digest", "document_id", "quote_digest", name="uq_watch_resolution"),
    )

    id = db.Column(db.Integer, primary_key=True)
    watch_id = db.Column(db.Integer, db.ForeignKey("watches.id", ondelete="CASCADE"), nullable=False)
    revision_digest = db.Column(db.String(64), nullable=False)
    document_id = db.Column(db.Integer, db.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    quote_digest = db.Column(db.String(64), nullable=False)
    quote = db.Column(db.Text, nullable=False)
    resolved_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=db.func.now())

