import json
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from uuid import UUID

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import DateTime, and_, cast, func, select, tuple_

from ..agent.evidence import lock_owner, lock_owner_state
from ..agent.tasks import lock_watch_tasks, scrub_watch
from ..auth import current_user
from ..extensions import db
from ..matters.models import Matter, MatterGrant
from ..models import Document
from .calendar import InvalidMeetingDraft, decode_event_token
from .models import BriefMode, MeetingEnrollment, ReportMode, Watch
from .schedule import Meeting, next_due
from .sources import lock_source_access_revisions

enrollments_bp = Blueprint("meeting_enrollments", __name__, url_prefix="/meeting-enrollments")


@dataclass(frozen=True)
class EnrollmentDefinition:
    uid_sha256: str
    schedule_fingerprint: str
    title: str
    starts: tuple[str, ...]
    selection_start: str | None
    matter_id: int
    grant_id: int
    instruction: str
    lead_minutes: int

    def digest(self) -> str:
        return sha256(json.dumps([
            self.uid_sha256, self.schedule_fingerprint, self.title, self.starts, self.selection_start,
            self.matter_id, self.grant_id, self.instruction, self.lead_minutes,
        ], separators=(",", ":")).encode("utf-8")).hexdigest()

    def triggers(self) -> list[Meeting]:
        return [{
            "kind": "meeting",
            "uid_sha256": sha256(f"\x00{self.uid_sha256}:{start}".encode("ascii")).hexdigest(),
            "starts_at": start,
            "title": self.title,
            "lead_minutes": self.lead_minutes,
        } for start in self.starts]


def parse_instruction(value: object) -> str:
    if not isinstance(value, str) or len(value) > 2000 or "\x00" in value or not (instruction := value.strip()):
        raise ValueError("Instruction must contain 1 to 2000 characters.")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError("Instruction must be valid Unicode.") from None
    return instruction


def invalid_meeting_draft(error: str):
    return jsonify({"error": error, "code": "meeting_draft_invalid"}), 400


def _parse_definition(data, owner: tuple[int, int]) -> EnrollmentDefinition:
    if not isinstance(data, dict) or data.keys() != {
        "event_token", "selection", "matter_id", "grant_id", "instruction", "lead_minutes", "confirmed",
    }:
        raise ValueError("Send event_token, selection, matter_id, grant_id, instruction, lead_minutes and confirmed.")
    if data["confirmed"] is not True:
        raise ValueError("The user must explicitly confirm the meeting enrollment.")
    matter_id, grant_id, lead = data["matter_id"], data["grant_id"], data["lead_minutes"]
    if any(type(value) is not int or not 1 <= value <= 2_147_483_647 for value in (matter_id, grant_id)):
        raise ValueError("Choose a valid matter and grant.")
    if type(lead) is not int or not 1 <= lead <= 10080:
        raise ValueError("lead_minutes must be a whole number from 1 to 10080.")
    instruction = parse_instruction(data["instruction"])
    event = decode_event_token(data["event_token"], owner=owner, secret=current_app.config["SECRET_KEY"])
    if "occurrence_starts_at" not in event or "schedule_fingerprint" not in event:
        raise InvalidMeetingDraft("Import a recurring meeting to enroll occurrences.")
    occurrence_starts = event["occurrence_starts_at"]
    selection = data["selection"]
    if selection == "series":
        starts, selection_start = tuple(occurrence_starts), None
    elif (
        isinstance(selection, dict) and selection.keys() == {"starts_at"}
        and selection["starts_at"] in occurrence_starts
    ):
        selection_start = selection["starts_at"]
        starts = (selection_start,)
    else:
        raise ValueError("Select the series or exactly one listed meeting start.")
    return EnrollmentDefinition(
        event["uid_sha256"], event["schedule_fingerprint"], event["title"], starts, selection_start,
        matter_id, grant_id, instruction, lead,
    )


def _owned_enrollments(owner: tuple[int, int]):
    return select(MeetingEnrollment).where(
        MeetingEnrollment.owner_id == owner[0], MeetingEnrollment.tenant_id == owner[1],
    )


def _active_for_uid(owner: tuple[int, int], uid_sha256: str):
    return _owned_enrollments(owner).where(
        MeetingEnrollment.calendar_uid_sha256 == uid_sha256, MeetingEnrollment.revoked_at.is_(None),
    )


def _future_meetings(now: datetime):
    return select(Watch.id).where(
        Watch.revoked_at.is_(None), db.text("trigger ->> 'kind' = 'meeting'"),
        cast(Watch.trigger["starts_at"].as_string(), DateTime(timezone=True)) > now,
    )


def has_active_enrollment(owner: tuple[int, int], uid_sha256: str) -> bool:
    future = _future_meetings(_clock()).where(Watch.meeting_enrollment_id == MeetingEnrollment.id)
    return db.session.scalar(select(_active_for_uid(owner, uid_sha256).where(future.exists()).exists()))


def _clock() -> datetime:
    if db.session.get_bind().dialect.name == "postgresql":
        return db.session.scalar(select(func.clock_timestamp()))
    return datetime.now(timezone.utc)


def _active_grants(owner_id: int, grant_scopes: set[tuple[int, int]]) -> set[tuple[int, int]]:
    if not grant_scopes:
        return set()
    rows = db.session.execute(select(MatterGrant.id, MatterGrant.matter_id).where(
        tuple_(MatterGrant.id, MatterGrant.matter_id).in_(grant_scopes),
        MatterGrant.user_id == owner_id, MatterGrant.revoked_at.is_(None),
    ).order_by(MatterGrant.id).with_for_update(read=True, of=MatterGrant))
    return {(grant_id, matter_id) for grant_id, matter_id in rows}


def _bindings(query, owner: tuple[int, int]) -> list[tuple[MeetingEnrollment, bool]]:
    rows = db.session.execute(query.add_columns(Matter.source_access_revisions).outerjoin(
        Matter, and_(Matter.id == MeetingEnrollment.matter_id, Matter.tenant_id == owner[1]),
    )).all()
    document_ids = {
        int(document_id) for enrollment, pins in rows if enrollment.revoked_at is None and pins
        for document_id in pins
    }
    if not document_ids:
        return [(enrollment, False) for enrollment, _ in rows]
    revisions = {str(document_id): revision for document_id, revision in db.session.execute(
        select(Document.id, Document.watch_access_revision).where(
            Document.tenant_id == owner[1], Document.id.in_(document_ids),
        ).order_by(Document.id).with_for_update(read=True),
    )}
    valid_pins = {
        enrollment.id: (enrollment.grant_id, enrollment.matter_id)
        for enrollment, pins in rows
        if enrollment.revoked_at is None and pins and all(revisions.get(key) == value for key, value in pins.items())
    }
    active_grants = _active_grants(owner[0], set(valid_pins.values()))
    return [(enrollment, valid_pins.get(enrollment.id) in active_grants) for enrollment, _ in rows]


def enrollment_bindings(
    owner: tuple[int, int], enrollment_ids: set[int],
) -> dict[int, tuple[MeetingEnrollment, bool]]:
    if not enrollment_ids:
        return {}
    query = _owned_enrollments(owner).where(MeetingEnrollment.id.in_(enrollment_ids))
    return {enrollment.id: (enrollment, allowed) for enrollment, allowed in _bindings(query, owner)}


def remembered_matter_id(owner: tuple[int, int], uid_sha256: str) -> int | None:
    query = _active_for_uid(owner, uid_sha256).where(MeetingEnrollment.selection_start.is_(None)).order_by(
        MeetingEnrollment.id.desc(),
    )
    return next((enrollment.matter_id for enrollment, allowed in _bindings(query, owner) if allowed), None)


def _receipt(enrollment_id: int, status: int):
    watch_ids = db.session.scalars(select(Watch.id).where(
        Watch.meeting_enrollment_id == enrollment_id,
    ).order_by(Watch.id)).all()
    return jsonify({"id": enrollment_id, "watch_ids": list(watch_ids)}), status


def _not_found():
    return jsonify({"error": "Meeting enrollment not found"}), 404


@enrollments_bp.post("")
def create_enrollment():
    user = current_user()
    owner = user.id, user.tenant_id
    key = request.headers.get("Idempotency-Key")
    try:
        if key is None or str(UUID(key)) != key:
            return jsonify({"error": "Idempotency-Key must be a canonical UUID."}), 400
    except ValueError:
        return jsonify({"error": "Idempotency-Key must be a canonical UUID."}), 400
    try:
        definition = _parse_definition(request.get_json(silent=True), owner)
    except InvalidMeetingDraft as error:
        return invalid_meeting_draft(str(error))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    if lock_owner_state(*owner, exclusive=True) is not True:
        return jsonify({"error": "Unauthorized"}), 401
    digest = definition.digest()
    existing = db.session.scalar(_owned_enrollments(owner).where(MeetingEnrollment.confirmation_key == key))
    if existing is not None:
        if existing.definition_sha256 != digest:
            return jsonify({"error": "This confirmation is bound to a different enrollment definition."}), 409
        return _receipt(existing.id, 200)
    duplicate = db.session.scalar(_owned_enrollments(owner).where(
        MeetingEnrollment.definition_sha256 == digest,
    ))
    if duplicate is not None:
        if duplicate.revoked_at is not None:
            return jsonify({"error": "This exact enrollment was revoked. Reimporting cannot restart it."}), 409
        return jsonify({"error": "This enrollment has already been confirmed with a different key."}), 409

    pins = db.session.scalar(select(Matter.source_access_revisions).where(
        Matter.id == definition.matter_id, Matter.tenant_id == owner[1],
    ))
    ids = sorted(map(int, pins)) if pins else []
    if (
        not ids or lock_source_access_revisions(owner[1], ids) != pins
        or not _active_grants(owner[0], {(definition.grant_id, definition.matter_id)})
    ):
        return jsonify({"error": "Matter, active grant or pinned source not found"}), 404

    now = _clock()
    future = _future_meetings(now)
    changed_schedule = _active_for_uid(owner, definition.uid_sha256).where(
        MeetingEnrollment.schedule_fingerprint != definition.schedule_fingerprint,
        future.where(Watch.meeting_enrollment_id == MeetingEnrollment.id).exists(),
    )
    if definition.selection_start is not None:
        changed_schedule = changed_schedule.where(MeetingEnrollment.selection_start.is_(None))
    if db.session.scalar(select(changed_schedule.exists())):
        return jsonify({"error": "Revoke the conflicting enrollment before confirming a changed series."}), 409

    triggers = definition.triggers()
    collision_uids = [definition.uid_sha256, *(trigger["uid_sha256"] for trigger in triggers)]
    conflict = db.session.scalar(future.where(
        Watch.owner_id == owner[0], Watch.tenant_id == owner[1],
        Watch.trigger["uid_sha256"].as_string().in_(collision_uids),
    ).limit(1))
    if conflict is not None:
        return jsonify({"error": "Revoke the existing watch for this meeting or occurrence before confirming."}), 409

    due_dates = [next_due(trigger, now, first=True) for trigger in triggers]
    if any(due is None for due in due_dates):
        return invalid_meeting_draft("A selected meeting has already started. Import the .ics file again.")
    enrollment = MeetingEnrollment(
        owner_id=owner[0], tenant_id=owner[1], calendar_uid_sha256=definition.uid_sha256,
        matter_id=definition.matter_id, grant_id=definition.grant_id,
        selection_start=datetime.fromisoformat(definition.selection_start) if definition.selection_start else None,
        confirmation_key=key, definition_sha256=digest, schedule_fingerprint=definition.schedule_fingerprint,
    )
    db.session.add(enrollment)
    db.session.flush()
    watches = [Watch(
        owner_id=owner[0], tenant_id=owner[1], meeting_enrollment_id=enrollment.id,
        instruction=definition.instruction, source_document_ids=ids, source_access_revisions=pins,
        brief_mode=BriefMode.STANDING, report_mode=ReportMode.SUMMARY, trigger=trigger, created_at=now, next_due_at=due,
    ) for trigger, due in zip(triggers, due_dates, strict=True)]
    db.session.add_all(watches)
    db.session.flush()
    response = {"id": enrollment.id, "watch_ids": sorted(watch.id for watch in watches)}
    db.session.commit()
    return jsonify(response), 201


@enrollments_bp.get("/<uuid:confirmation_key>")
def enrollment_receipt(confirmation_key: UUID):
    user = current_user()
    owner = user.id, user.tenant_id
    if not lock_owner(*owner):
        return jsonify({"error": "Unauthorized"}), 401
    enrollment_id = db.session.scalar(_owned_enrollments(owner).with_only_columns(MeetingEnrollment.id).where(
        MeetingEnrollment.confirmation_key == str(confirmation_key),
    ))
    return _not_found() if enrollment_id is None else _receipt(enrollment_id, 200)


@enrollments_bp.post("/<int:enrollment_id>/revoke")
def revoke_enrollment(enrollment_id: int):
    user = current_user()
    owner = user.id, user.tenant_id
    if lock_owner_state(*owner, exclusive=True) is not True:
        return jsonify({"error": "Unauthorized"}), 401
    enrollment = db.session.scalar(_owned_enrollments(owner).where(MeetingEnrollment.id == enrollment_id))
    if enrollment is None:
        return _not_found()
    if enrollment.revoked_at is None:
        watches = db.session.scalars(select(Watch).where(
            Watch.meeting_enrollment_id == enrollment.id,
        ).order_by(Watch.id).with_for_update()).all()
        now = _clock()
        enrollment.revoked_at = now
        for watch in watches:
            tasks = lock_watch_tasks(watch.id)
            watch.revoked_at = watch.revoked_at or now
            watch.next_due_at = None
            scrub_watch(watch, tasks)
    db.session.commit()
    return "", 204
