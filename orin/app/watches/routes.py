from datetime import datetime, timezone
from uuid import UUID

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import func, select
from werkzeug.exceptions import RequestEntityTooLarge

from ..agent.evidence import lock_owner, lock_owner_state
from ..agent.models import State
from ..agent.tasks import TaskScope, lock_watch_tasks, reconcile_watch_access, scrub_watch, task_view
from ..auth import authenticate_request, current_user
from ..extensions import db
from .briefs import action_view
from .calendar import (
    MAX_CALENDAR_BYTES,
    InvalidMeetingDraft,
    issue_event_token,
    parse_calendar_event,
    parse_meeting_trigger,
)
from .enrollments import (
    enrollment_bindings,
    enrollments_bp,
    has_active_enrollment,
    invalid_meeting_draft,
    parse_instruction,
    remembered_matter_id,
)
from .models import BriefAction, BriefMode, MeetingEnrollment, Outcome, ReportMode, Watch, WatchResolution, WatchRun
from .resolutions import current_resolutions, discard_expired_resolutions
from .schedule import next_due, parse_trigger, suggest_trigger
from .sources import MAX_SOURCE_DOCUMENTS, lock_authorized_sources, sources_are_authorized

watches_bp = Blueprint("watches", __name__, url_prefix="/api/v1/watches")
watches_bp.register_blueprint(enrollments_bp)


@watches_bp.before_request
def require_user():
    error = authenticate_request()
    if error is not None:
        return error
    if current_user() is None:
        return jsonify({"error": "A user account is required"}), 401


@watches_bp.after_request
def no_watch_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def _parse_definition(data, owner):
    fields = {"instruction", "source_document_ids", "trigger", "confirmed"}
    if not isinstance(data, dict) or data.keys() - {"brief_mode", "report_mode"} != fields:
        raise ValueError(
            "Send instruction, source_document_ids, trigger, confirmed and optionally brief_mode and report_mode."
        )
    if data["confirmed"] is not True:
        raise ValueError("The user must explicitly confirm the watch.")
    instruction = parse_instruction(data["instruction"])
    ids = data["source_document_ids"]
    if (
        not isinstance(ids, list) or not 1 <= len(ids) <= MAX_SOURCE_DOCUMENTS
        or any(type(value) is not int or not 1 <= value <= 2_147_483_647 for value in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError(f"Choose 1 to {MAX_SOURCE_DOCUMENTS} distinct source document IDs.")
    raw_trigger = data["trigger"]
    if isinstance(raw_trigger, dict) and raw_trigger.get("kind") == "meeting":
        trigger = parse_meeting_trigger(raw_trigger, owner=owner, secret=current_app.config["SECRET_KEY"])
    else:
        trigger = parse_trigger(raw_trigger)
    mode = data.get("brief_mode", BriefMode.NONE)
    if mode not in (BriefMode.NONE, BriefMode.PROPOSE, BriefMode.STANDING):
        raise ValueError("brief_mode must be none, propose or standing.")
    if mode == BriefMode.STANDING and trigger["kind"] not in ("on_change", "meeting"):
        raise ValueError("Standing brief updates require an on-change watch.")
    report_mode = data.get("report_mode", ReportMode.SUMMARY)
    if report_mode not in (ReportMode.SUMMARY, ReportMode.OPEN_ITEMS):
        raise ValueError("report_mode must be summary or open_items.")
    if report_mode == ReportMode.OPEN_ITEMS and (trigger["kind"] != "weekly" or mode != BriefMode.NONE):
        raise ValueError("Open-item reports require a weekly watch with brief_mode none.")
    if trigger["kind"] == "meeting" and (mode != BriefMode.STANDING or report_mode != ReportMode.SUMMARY):
        raise ValueError("Meeting watches require brief_mode standing and report_mode summary.")
    return instruction, sorted(ids), trigger, mode, report_mode


def _owned_watches():
    user = current_user()
    return select(Watch).where(Watch.owner_id == user.id, Watch.tenant_id == user.tenant_id)


def _not_found():
    return jsonify({"error": "Watch not found"}), 404


@watches_bp.post("/timing-draft")
def draft_timing():
    data = request.get_json(silent=True)
    try:
        if not isinstance(data, dict) or data.keys() != {"instruction"}:
            raise ValueError("Send instruction.")
        instruction = parse_instruction(data["instruction"])
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    trigger = suggest_trigger(instruction)
    if trigger is None:
        return jsonify({
            "state": "needs_clarification",
            "message": (
                "Orin couldn't find a supported timing. Choose timing manually or try "
                "'Check every Friday at 09:00 UTC'."
            ),
        })
    return jsonify({"state": "suggested", "trigger": trigger})


@watches_bp.post("/meeting-draft")
def draft_meeting():
    body_limit = MAX_CALENDAR_BYTES + 8 * 1024
    if request.max_content_length is not None:
        body_limit = min(body_limit, request.max_content_length)
    request.max_content_length = body_limit
    try:
        uploads = request.files.getlist("file")
    except RequestEntityTooLarge:
        return jsonify({"error": "Choose one .ics file no larger than 64 KiB."}), 413
    if len(uploads) != 1 or not (uploads[0].filename or "").lower().endswith(".ics"):
        return jsonify({"error": "Send one .ics file in the file field."}), 400
    raw = uploads[0].stream.read(MAX_CALENDAR_BYTES + 1)
    if len(raw) > MAX_CALENDAR_BYTES:
        return jsonify({"error": "Choose one .ics file no larger than 64 KiB."}), 413
    try:
        event = parse_calendar_event(raw, datetime.now(timezone.utc))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    user = current_user()
    owner = user.id, user.tenant_id
    event_view = {"title": event["title"], "starts_at": event["starts_at"]}
    draft = {"event": event_view, "event_token": issue_event_token(
        event, owner=owner, secret=current_app.config["SECRET_KEY"],
    )}
    if "occurrence_starts_at" in event:
        event_view["occurrence_starts_at"] = event["occurrence_starts_at"]
        if not lock_owner(*owner):
            return jsonify({"error": "Unauthorized"}), 401
        if (matter_id := remembered_matter_id(owner, event["uid_sha256"])) is not None:
            draft["remembered_matter_id"] = matter_id
    return jsonify(draft)


def _confirmed_definition(watch: Watch):
    return watch.instruction, watch.source_document_ids, watch.trigger, watch.brief_mode, watch.report_mode


@watches_bp.post("")
def create_watch():
    user = current_user()
    owner = (user.id, user.tenant_id)
    try:
        definition = _parse_definition(request.get_json(silent=True), owner)
        key = request.headers.get("Idempotency-Key")
        if key is not None and str(UUID(key)) != key:
            raise ValueError("Idempotency-Key must be a canonical UUID.")
    except InvalidMeetingDraft as error:
        return invalid_meeting_draft(str(error))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    instruction, ids, trigger, mode, report_mode = definition
    if lock_owner_state(*owner, exclusive=key is not None or trigger["kind"] == "meeting") is not True:
        return jsonify({"error": "Unauthorized"}), 401
    if trigger["kind"] == "meeting" and not sources_are_authorized(user.tenant_id, ids):
        return jsonify({"error": "Source document not found"}), 404
    existing = db.session.scalar(_owned_watches().where(Watch.confirmation_key == key)) if key is not None else None
    if existing is not None:
        if _confirmed_definition(existing) != definition:
            return jsonify({"error": "This confirmation is bound to a different watch definition."}), 409
        return jsonify({"id": existing.id}), 200
    if trigger["kind"] == "meeting":
        previous = db.session.scalars(_owned_watches().where(
            db.text("trigger ->> 'kind' = 'meeting'"),
            Watch.trigger["uid_sha256"].as_string() == trigger["uid_sha256"],
        )).all()
        for watch in previous:
            if _confirmed_definition(watch) == definition:
                return jsonify({"id": watch.id}), 200
        if any(watch.revoked_at is None for watch in previous):
            return jsonify({"error": "Revoke the existing watch for this meeting before confirming new details."}), 409
        if has_active_enrollment(owner, trigger["uid_sha256"]):
            return jsonify({"error": "Revoke the active meeting enrollment before confirming a standalone watch."}), 409
    if trigger["kind"] != "meeting" and not sources_are_authorized(user.tenant_id, ids):
        return jsonify({"error": "Source document not found"}), 404
    now = (
        db.session.scalar(select(func.clock_timestamp()))
        if trigger["kind"] == "meeting" and db.session.get_bind().dialect.name == "postgresql"
        else datetime.now(timezone.utc)
    )
    due_at = next_due(trigger, now, first=True)
    if due_at is None:
        return invalid_meeting_draft("The meeting has already started. Import a future meeting.")
    watch = Watch(
        owner_id=user.id, tenant_id=user.tenant_id, instruction=instruction, source_document_ids=ids,
        confirmation_key=key, brief_mode=mode, report_mode=report_mode,
        trigger=trigger, created_at=now, next_due_at=due_at,
    )
    db.session.add(watch)
    db.session.flush()
    watch_id = watch.id
    db.session.commit()
    return jsonify({"id": watch_id}), 201


@watches_bp.get("")
def list_watches():
    user = current_user()
    owner = user.id, user.tenant_id
    if not lock_owner(*owner):
        return jsonify({"error": "Unauthorized"}), 401
    watches = db.session.scalars(_owned_watches().order_by(Watch.id.desc())).all()
    bindings = enrollment_bindings(owner, {
        watch.meeting_enrollment_id for watch in watches if watch.meeting_enrollment_id is not None
    })
    return jsonify({"watches": [_watch_view(watch, bindings.get(watch.meeting_enrollment_id)) for watch in watches]})


def _watch_view(watch: Watch, binding: tuple[MeetingEnrollment, bool] | None) -> dict:
    coverage = watch.coverage
    due_at, full_coverage_at = watch.next_due_at, watch.last_full_coverage_at
    if binding is not None and not binding[1] and watch.revoked_at is None:
        coverage, due_at, full_coverage_at = {"kind": "access_unavailable"}, None, None
    result = {
        "id": watch.id,
        "instruction": watch.instruction,
        "source_document_ids": watch.source_document_ids,
        "trigger": watch.trigger,
        "brief_mode": watch.brief_mode,
        "report_mode": watch.report_mode,
        "created_at": watch.created_at.isoformat(),
        "next_due_at": due_at.isoformat() if due_at is not None else None,
        "revoked_at": watch.revoked_at.isoformat() if watch.revoked_at else None,
        "last_checked_at": watch.last_checked_at.isoformat() if watch.last_checked_at else None,
        "last_full_coverage_at": full_coverage_at.isoformat() if full_coverage_at else None,
        "coverage": coverage,
        "last_outcome": Outcome.INCOMPLETE if coverage == {"kind": "access_unavailable"} else watch.last_outcome,
    }
    if binding is not None:
        enrollment, _ = binding
        result.update(
            meeting_enrollment_id=enrollment.id,
            matter_id=enrollment.matter_id,
            meeting_enrollment_scope="occurrence" if enrollment.selection_start is not None else "series",
            meeting_enrollment_revoked_at=enrollment.revoked_at.isoformat() if enrollment.revoked_at else None,
        )
    return result


def _run_view(run: WatchRun, view: dict | None) -> dict:
    outcome, report, citations = run.outcome, run.report, run.citations or []
    state = question = result = None
    if view is not None:
        state, question, result = view["state"], view["question"], view["result"]
        if state == State.COMPLETED and view["outcome"] == "quiet":
            outcome = Outcome.QUIET
        elif state == State.COMPLETED and result is not None:
            outcome, report, citations = Outcome.REPORT, result["text"], result["citations"]
        elif state == State.WAITING:
            outcome, report = Outcome.QUESTION, question["text"]
        elif state == State.BLOCKED:
            outcome = Outcome.INCOMPLETE
        elif state == State.FAILED:
            outcome = Outcome.FAILED
    return {
        "id": run.id,
        "scheduled_for": run.scheduled_for.isoformat(),
        "finished_at": run.finished_at.isoformat(),
        "outcome": outcome,
        "report": report,
        "citations": citations,
        "task_id": run.task_id,
        "state": state,
        "task_outcome": view["outcome"] if view is not None else None,
        "superseded": view["superseded"] if view is not None else run.superseded,
        "question": question,
        "result": result,
    }


def _lock_watch_history(watch_id: int):
    user = current_user()
    if not lock_owner(user.id, user.tenant_id):
        return None
    watch = db.session.scalar(
        _owned_watches().where(Watch.id == watch_id, Watch.revoked_at.is_(None))
        .with_for_update().execution_options(populate_existing=True)
    )
    if watch is None:
        return None
    tasks = lock_watch_tasks(watch.id)
    sources = lock_authorized_sources(watch.tenant_id, watch.source_document_ids)
    if not reconcile_watch_access(watch, sources, tasks):
        db.session.commit()
        return None
    if watch.report_mode == ReportMode.OPEN_ITEMS and sources.snapshot is not None:
        discard_expired_resolutions(watch.id, sources.revisions)
    return watch, tasks, sources


@watches_bp.get("/<int:watch_id>/runs")
def list_runs(watch_id):
    history = _lock_watch_history(watch_id)
    if history is None:
        return _not_found()
    watch, tasks, sources = history
    runs = db.session.scalars(
        select(WatchRun).where(WatchRun.watch_id == watch.id)
        .order_by(WatchRun.scheduled_for.desc())
    ).all()
    actions = {}
    if watch.brief_mode != BriefMode.NONE:
        actions = {action.run_id: action for action in db.session.scalars(
            select(BriefAction).join(WatchRun).where(WatchRun.watch_id == watch.id)
        )}
    latest = max((action.revision or 0 for action in actions.values()), default=0)
    views = []
    for run in runs:
        task = tasks.get(run.task_id)
        view = _run_view(run, task_view(TaskScope(task, run, watch, tasks), sources) if task else None)
        if action := actions.get(run.id):
            view["brief_action"] = action_view(run, action, latest, view["report"] is not None)
        views.append(view)
    response = {"runs": views}
    if watch.report_mode == ReportMode.OPEN_ITEMS:
        resolutions = db.session.scalars(
            current_resolutions(watch.id, sources.revisions).order_by(WatchResolution.id)
        ) if sources.snapshot is not None else ()
        response["remembered_resolutions"] = [{
            "id": resolution.id, "document_id": resolution.document_id,
            "quote": resolution.quote, "resolved_at": resolution.resolved_at.isoformat(),
        } for resolution in resolutions]
    db.session.commit()
    return jsonify(response)


@watches_bp.post("/<int:watch_id>/resolutions/<int:resolution_id>/forget")
def forget_resolution(watch_id, resolution_id):
    history = _lock_watch_history(watch_id)
    if history is None:
        return _not_found()
    watch, _, sources = history
    resolution = None
    if watch.report_mode == ReportMode.OPEN_ITEMS and sources.snapshot is not None:
        resolution = db.session.scalar(
            current_resolutions(watch.id, sources.revisions).where(WatchResolution.id == resolution_id)
        )
    if resolution is None:
        db.session.commit()
        return _not_found()
    db.session.delete(resolution)
    db.session.commit()
    return "", 204


@watches_bp.post("/<int:watch_id>/revoke")
def revoke_watch(watch_id):
    candidate = db.session.scalar(_owned_watches().where(Watch.id == watch_id))
    if candidate is None or not lock_owner(candidate.owner_id, candidate.tenant_id):
        return _not_found()
    watch = db.session.scalar(
        _owned_watches().where(Watch.id == watch_id).with_for_update().execution_options(populate_existing=True)
    )
    if watch is None:
        return _not_found()
    tasks = lock_watch_tasks(watch.id)
    if watch.revoked_at is None:
        watch.revoked_at = datetime.now(timezone.utc)
        scrub_watch(watch, tasks)
    db.session.commit()
    return "", 204
