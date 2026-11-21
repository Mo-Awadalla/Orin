from datetime import datetime, timezone

from flask import Blueprint, jsonify, request
from sqlalchemy import delete, select

from ..auth import authenticate_request, current_user
from ..extensions import db
from .models import Watch, WatchRun
from .schedule import next_due, parse_trigger
from .sources import MAX_SOURCE_DOCUMENTS, owner_is_active, sources_are_authorized


watches_bp = Blueprint("watches", __name__, url_prefix="/api/v1/watches")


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


def _parse_definition(data):
    if not isinstance(data, dict) or set(data) != {"instruction", "source_document_ids", "trigger", "confirmed"}:
        raise ValueError("Send instruction, source_document_ids, trigger and confirmed.")
    if data["confirmed"] is not True:
        raise ValueError("The user must explicitly confirm the watch.")
    instruction = data["instruction"]
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 2000 or "\x00" in instruction:
        raise ValueError("Instruction must contain 1 to 2000 characters.")
    try:
        instruction.encode("utf-8")
    except UnicodeError:
        raise ValueError("Instruction must be valid Unicode.") from None
    ids = data["source_document_ids"]
    if (
        not isinstance(ids, list) or not 1 <= len(ids) <= MAX_SOURCE_DOCUMENTS
        or any(type(value) is not int or not 1 <= value <= 2_147_483_647 for value in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError(f"Choose 1 to {MAX_SOURCE_DOCUMENTS} distinct source document IDs.")
    return instruction.strip(), sorted(ids), parse_trigger(data["trigger"])


def _owned_watches():
    user = current_user()
    return select(Watch).where(Watch.owner_id == user.id, Watch.tenant_id == user.tenant_id)


def _not_found():
    return jsonify({"error": "Watch not found"}), 404


@watches_bp.post("")
def create_watch():
    try:
        instruction, ids, trigger = _parse_definition(request.get_json(silent=True))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    user = current_user()
    if not owner_is_active(user.id, user.tenant_id):
        return jsonify({"error": "Unauthorized"}), 401
    if not sources_are_authorized(user.tenant_id, ids):
        return jsonify({"error": "Source document not found"}), 404
    now = datetime.now(timezone.utc)
    watch = Watch(
        owner_id=user.id, tenant_id=user.tenant_id, instruction=instruction, source_document_ids=ids,
        trigger=trigger, created_at=now, next_due_at=next_due(trigger, now, first=True),
    )
    db.session.add(watch)
    db.session.flush()
    watch_id = watch.id
    db.session.commit()
    return jsonify({"id": watch_id}), 201


@watches_bp.get("")
def list_watches():
    user = current_user()
    if not owner_is_active(user.id, user.tenant_id):
        return jsonify({"error": "Unauthorized"}), 401
    watches = db.session.scalars(_owned_watches().order_by(Watch.id.desc())).all()
    return jsonify({"watches": [{
        "id": watch.id,
        "instruction": watch.instruction,
        "source_document_ids": watch.source_document_ids,
        "trigger": watch.trigger,
        "created_at": watch.created_at.isoformat(),
        "next_due_at": watch.next_due_at.isoformat(),
        "revoked_at": watch.revoked_at.isoformat() if watch.revoked_at else None,
        "last_checked_at": watch.last_checked_at.isoformat() if watch.last_checked_at else None,
        "last_outcome": watch.last_outcome,
    } for watch in watches]})


@watches_bp.get("/<int:watch_id>/runs")
def list_runs(watch_id):
    watch = db.session.scalar(
        _owned_watches().where(Watch.id == watch_id, Watch.revoked_at.is_(None)).with_for_update(read=True)
    )
    if (
        watch is None or not owner_is_active(watch.owner_id, watch.tenant_id)
        or not sources_are_authorized(watch.tenant_id, watch.source_document_ids)
    ):
        return _not_found()
    runs = db.session.scalars(
        select(WatchRun).where(WatchRun.watch_id == watch.id, WatchRun.outcome.is_not(None))
        .order_by(WatchRun.scheduled_for.desc())
    ).all()
    return jsonify({"runs": [{
        "id": run.id,
        "scheduled_for": run.scheduled_for.isoformat(),
        "finished_at": run.finished_at.isoformat(),
        "outcome": run.outcome,
        "report": run.report,
        "citations": run.citations or [],
    } for run in runs]})


@watches_bp.post("/<int:watch_id>/revoke")
def revoke_watch(watch_id):
    watch = db.session.scalar(_owned_watches().where(Watch.id == watch_id).with_for_update())
    if watch is None or not owner_is_active(watch.owner_id, watch.tenant_id):
        return _not_found()
    if watch.revoked_at is None:
        watch.revoked_at = datetime.now(timezone.utc)
        watch.prior_snapshot = None
        db.session.execute(delete(WatchRun).where(WatchRun.watch_id == watch.id, WatchRun.outcome.is_(None)))
    db.session.commit()
    return "", 204
