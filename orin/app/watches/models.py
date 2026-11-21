from datetime import datetime
from enum import StrEnum
from typing import TypedDict

from ..extensions import db


class Outcome(StrEnum):
    BASELINE = "baseline"
    UNCHANGED = "unchanged"
    QUIET = "quiet"
    REPORT = "report"
    QUESTION = "question"
    INCOMPLETE = "incomplete"
    FAILED = "failed"


class Citation(TypedDict):
    document_id: int
    quote: str


class Watch(db.Model):
    __tablename__ = "watches"
    __table_args__ = (
        db.Index("ix_watches_owner_tenant", "owner_id", "tenant_id"),
        db.Index("ix_watches_due", "next_due_at", "id", postgresql_where=db.text("revoked_at IS NULL")),
    )

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id"), nullable=False)
    instruction = db.Column(db.String(2000), nullable=False)
    source_document_ids = db.Column(db.JSON, nullable=False)
    trigger = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)
    next_due_at = db.Column(db.DateTime(timezone=True), nullable=False)
    revoked_at = db.Column(db.DateTime(timezone=True))
    prior_snapshot = db.Column(db.JSON(none_as_null=True))
    last_checked_at = db.Column(db.DateTime(timezone=True))
    last_outcome = db.Column(db.Enum(
        Outcome, values_callable=lambda outcomes: [outcome.value for outcome in outcomes],
        native_enum=False, create_constraint=True, name="ck_watches_outcome", length=10,
    ))


class WatchRun(db.Model):
    __tablename__ = "watch_runs"
    __table_args__ = (
        db.UniqueConstraint("watch_id", "scheduled_for", name="uq_watch_runs_scheduled"),
        db.CheckConstraint(
            "(outcome IS NULL AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL AND finished_at IS NULL) "
            "OR (outcome IS NOT NULL AND lease_token IS NULL AND lease_expires_at IS NULL AND finished_at IS NOT NULL)",
            name="ck_watch_runs_lease",
        ),
        db.CheckConstraint(
            "(outcome IS NOT NULL AND outcome IN ('report', 'question') AND report IS NOT NULL AND citations IS NOT NULL) "
            "OR ((outcome IS NULL OR outcome NOT IN ('report', 'question')) AND report IS NULL AND citations IS NULL)",
            name="ck_watch_runs_report",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    watch_id = db.Column(db.Integer, db.ForeignKey("watches.id", ondelete="CASCADE"), nullable=False)
    scheduled_for = db.Column(db.DateTime(timezone=True), nullable=False)
    attempts = db.Column(db.Integer, nullable=False)
    lease_token = db.Column(db.String(32))
    lease_expires_at = db.Column(db.DateTime(timezone=True))
    finished_at = db.Column(db.DateTime(timezone=True))
    outcome = db.Column(db.Enum(
        Outcome, values_callable=lambda outcomes: [outcome.value for outcome in outcomes],
        native_enum=False, create_constraint=True, name="ck_watch_runs_outcome", length=10,
    ))
    report = db.Column(db.String(4000))
    citations = db.Column(db.JSON(none_as_null=True))

    def finish(self, now: datetime, outcome: Outcome, report: str | None, citations: list[Citation] | None):
        self.outcome = outcome
        self.report = report
        self.citations = citations
        self.finished_at = now
        self.lease_token = None
        self.lease_expires_at = None
