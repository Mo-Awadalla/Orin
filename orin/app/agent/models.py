from enum import StrEnum

from ..extensions import db


class State(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING = "waiting"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    FAILED = "failed"


class BlockReason(StrEnum):
    ACCESS_CHANGED = "source_access_changed"
    SUPERSEDED = "source_superseded"
    MEETING_STARTED = "meeting_started"


class AgentTask(db.Model):
    __tablename__ = "agent_tasks"
    __table_args__ = (
        db.CheckConstraint(
            "state IN ('queued', 'running', 'waiting', 'completed', 'blocked', 'failed')",
            name="ck_agent_tasks_state",
        ),
        db.CheckConstraint("model_calls >= 0", name="ck_agent_tasks_model_calls"),
        db.CheckConstraint(
            "(state = 'running' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
            "(state != 'running' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_agent_tasks_lease",
        ),
        db.Index("ix_agent_tasks_claim", "state", "lease_expires_at"),
    )

    id = db.Column(db.String(32), primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    goal = db.Column(db.Text, nullable=False)
    source_versions = db.Column(db.JSON, nullable=False)
    state = db.Column(db.String(12), nullable=False)
    model_calls = db.Column(db.Integer, nullable=False, default=0)
    lease_token = db.Column(db.String(32))
    lease_expires_at = db.Column(db.DateTime(timezone=True))
    weekly_retry_at = db.Column(db.DateTime(timezone=True))
    turns = db.Column(db.JSON, nullable=False, default=list)
    steps = db.Column(db.JSON, nullable=False, default=list)
    result = db.Column(db.JSON)
    outcome = db.Column(db.String(32))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=db.func.now())

    def release(self, state: State, outcome: str | None = None) -> None:
        self.state = state
        self.outcome = outcome
        self.lease_token = None
        self.lease_expires_at = None

    def block(self, reason: BlockReason = BlockReason.ACCESS_CHANGED) -> None:
        self.release(State.BLOCKED, reason)
        self.turns = []
        self.result = None

    def pending_question(self) -> dict | None:
        if self.state != State.WAITING:
            return None
        turn = self.turns[-1]
        if turn["tool"] == "report_open_items":
            citation = turn["items"][turn["index"]]["citation"]
            return {"id": turn["id"], "text": citation["quote"], "kind": "item_status", "citation": citation}
        return {"id": turn["id"], "text": turn["text"]}

    def view(self) -> dict:
        result = self.result
        if self.state == State.BLOCKED:
            if self.outcome == BlockReason.MEETING_STARTED:
                text = "The meeting started before this task could finish."
            elif self.outcome == BlockReason.SUPERSEDED:
                text = "The task was blocked because a newer version of its sources is available."
            else:
                text = "The task was blocked because its source access changed."
            result = {"text": text, "citations": []}
        return {
            "id": self.id,
            "state": self.state,
            "question": self.pending_question(),
            "result": result,
            "steps": self.steps,
            "outcome": self.outcome,
        }
