from datetime import datetime, timezone

from flask import Blueprint, jsonify, request
from sqlalchemy import and_, or_, select

from ..agent.models import AgentTask, State
from ..agent.tasks import TaskScope, lock_watch_tasks, verified_evidence
from ..auth import current_user
from ..extensions import db
from ..models import User
from ..watches.briefs import latest_revision
from ..watches.models import BriefAction, Watch, WatchRun
from ..watches.sources import AuthorizedSources, lock_authorized_sources
from .access import lock_active_users, lock_matter, no_store, require_user_bearer
from .models import Handoff, Matter, MatterGrant

handoffs_bp = Blueprint("handoffs", __name__, url_prefix="/api/v1/handoffs")
handoffs_bp.before_request(require_user_bearer)
handoffs_bp.after_request(no_store)


def _error(message: str, status: int):
    return jsonify({"error": message}), status


def _not_found():
    return _error("Handoff not found", 404)


def _stale():
    return _error("The reviewed result is no longer available to share", 409)


def _is_id(value: object) -> bool:
    return type(value) is int and 1 <= value <= 2_147_483_647


def _profile(user: User) -> dict:
    return {"id": user.id, "name": user.name, "email": user.email}


def _active_grants(matter_id: int, user_ids: set[int]) -> dict[int, int]:
    return dict(db.session.execute(select(MatterGrant.user_id, MatterGrant.id).where(
        MatterGrant.matter_id == matter_id, MatterGrant.user_id.in_(user_ids), MatterGrant.revoked_at.is_(None),
    )).all())


def _watch_for_run(run_id: int, owner_id: int, tenant_id: int, *, lock: bool = True) -> Watch | None:
    query = select(Watch).join(WatchRun, WatchRun.watch_id == Watch.id).where(
        WatchRun.id == run_id, Watch.owner_id == owner_id, Watch.tenant_id == tenant_id,
    )
    if lock:
        query = query.with_for_update(of=Watch).execution_options(populate_existing=True)
    return db.session.scalar(query)


def _matter_covers(matter: Matter, sources: AuthorizedSources) -> bool:
    return sources.access_revisions.items() <= matter.source_access_revisions.items()


def _reviewed_result(
    watch: Watch, run_id: int, tasks: dict[str, AgentTask], sources: AuthorizedSources,
) -> dict | None:
    run = db.session.scalar(select(WatchRun).where(WatchRun.id == run_id, WatchRun.watch_id == watch.id))
    task = tasks.get(run.task_id) if run is not None else None
    if task is None or task.state != State.COMPLETED or task.outcome == "quiet" or not isinstance(task.result, dict):
        return None
    if verified_evidence(TaskScope(task, run, watch, tasks), sources) is None:
        return None
    action = db.session.get(BriefAction, run_id)
    if action is not None and (action.revision is None or action.revision != latest_revision(watch.id)):
        return None

    text = task.result.get("text")
    citations = task.result.get("citations")
    if not isinstance(text, str) or not text.strip() or not isinstance(citations, list) or not citations:
        return None
    selected = set(watch.source_document_ids)
    projected = []
    for citation in citations:
        if not isinstance(citation, dict):
            return None
        document_id, name, quote, version = (
            citation.get(key) for key in ("document_id", "name", "quote", "version")
        )
        if (
            not _is_id(document_id) or document_id not in selected or not isinstance(name, str)
            or not isinstance(quote, str) or not quote.strip() or version not in ("before", "after")
        ):
            return None
        projected.append({"document_id": document_id, "name": name, "quote": quote, "version": version})
    return {"text": text, "citations": projected}


@handoffs_bp.get("/options")
def handoff_options():
    run_id = request.args.get("run_id", type=int)
    if not _is_id(run_id):
        return _error("Expected a run_id", 400)
    user = current_user()
    owner_id, tenant_id = user.id, user.tenant_id
    candidate = _watch_for_run(run_id, owner_id, tenant_id, lock=False)
    if candidate is None:
        return _not_found()
    selected = set(map(str, candidate.source_document_ids))
    owner_matters = select(MatterGrant.matter_id).where(
        MatterGrant.user_id == owner_id, MatterGrant.revoked_at.is_(None),
    )
    candidates = {}
    for matter_id, pins, recipient_id in db.session.execute(select(
        Matter.id, Matter.source_access_revisions, MatterGrant.user_id,
    ).join(MatterGrant, MatterGrant.matter_id == Matter.id).where(
        Matter.tenant_id == tenant_id, Matter.id.in_(owner_matters),
        MatterGrant.user_id != owner_id, MatterGrant.revoked_at.is_(None),
    )):
        if selected <= pins.keys():
            candidates.setdefault(matter_id, set()).add(recipient_id)

    users = lock_active_users(tenant_id, {owner_id}.union(*candidates.values()))
    if owner_id not in users:
        return _not_found()
    eligible = []
    for matter_id, ids in sorted(candidates.items()):
        recipient_ids = ids & users.keys()
        if not recipient_ids:
            continue
        matter = lock_matter(matter_id, tenant_id)
        if matter is None:
            continue
        grants = _active_grants(matter_id, recipient_ids | {owner_id})
        if owner_id in grants and len(grants) > 1:
            recipients = [_profile(users[peer]) for peer in sorted(grants) if peer != owner_id]
            eligible.append((matter, recipients))

    watch = _watch_for_run(run_id, owner_id, tenant_id)
    if watch is None:
        return _not_found()
    tasks = lock_watch_tasks(watch.id)
    sources = lock_authorized_sources(tenant_id, watch.source_document_ids)
    if sources is None:
        return _not_found()
    if _reviewed_result(watch, run_id, tasks, sources) is None:
        db.session.commit()
        return _stale()
    sent = set(db.session.execute(select(Handoff.matter_id, Handoff.recipient_id).where(
        Handoff.watch_run_id == run_id,
    )))
    matters = []
    for matter, recipients in eligible:
        available = [peer for peer in recipients if (matter.id, peer["id"]) not in sent]
        if available and _matter_covers(matter, sources):
            matters.append({"id": matter.id, "name": matter.name, "recipients": available})
    db.session.commit()
    return jsonify({"matters": matters})


@handoffs_bp.post("")
def create_handoff():
    data = request.get_json(silent=True)
    fields = ("run_id", "matter_id", "recipient_id")
    if (
        not isinstance(data, dict) or data.keys() != {*fields, "confirmed"}
        or data["confirmed"] is not True or not all(_is_id(data[key]) for key in fields)
    ):
        return _error("Expected run_id, matter_id, recipient_id and explicit confirmation", 400)
    run_id, matter_id, recipient_id = (data[key] for key in fields)
    user = current_user()
    owner_id, tenant_id = user.id, user.tenant_id
    if recipient_id == owner_id:
        return _not_found()
    ids = {owner_id, recipient_id}
    users = lock_active_users(tenant_id, ids)
    if owner_id not in users:
        return _not_found()
    matter = lock_matter(matter_id, tenant_id)
    if matter is None:
        return _not_found()
    grants = _active_grants(matter.id, ids) if len(users) == 2 else {}
    watch = _watch_for_run(run_id, owner_id, tenant_id)
    if watch is None:
        return _not_found()

    # The watch lock serializes creation. Replays disclose only the sender's original receipt ID.
    existing_id = db.session.scalar(select(Handoff.id).where(
        Handoff.watch_run_id == run_id, Handoff.matter_id == matter.id,
        Handoff.owner_id == owner_id, Handoff.recipient_id == recipient_id,
    ))
    if existing_id is not None:
        db.session.commit()
        return jsonify({"id": existing_id}), 200
    if len(grants) != 2 or not all(
        str(doc_id) in matter.source_access_revisions for doc_id in watch.source_document_ids
    ):
        return _not_found()
    tasks = lock_watch_tasks(watch.id)
    sources = lock_authorized_sources(tenant_id, watch.source_document_ids)
    if sources is None or not _matter_covers(matter, sources):
        return _not_found()
    if _reviewed_result(watch, run_id, tasks, sources) is None:
        db.session.commit()
        return _stale()

    receipt = Handoff(
        watch_run_id=run_id, matter_id=matter.id, owner_id=owner_id, recipient_id=recipient_id,
        owner_grant_id=grants[owner_id], recipient_grant_id=grants[recipient_id],
    )
    db.session.add(receipt)
    db.session.flush()
    receipt_id = receipt.id
    db.session.commit()
    return jsonify({"id": receipt_id}), 201


@handoffs_bp.get("")
def list_handoffs():
    user = current_user()
    user_id, tenant_id = user.id, user.tenant_id
    if user_id not in lock_active_users(tenant_id, {user_id}):
        return _not_found()
    current_recipient_grant = select(MatterGrant.id).where(
        MatterGrant.id == Handoff.recipient_grant_id, MatterGrant.matter_id == Handoff.matter_id,
        MatterGrant.user_id == user_id, MatterGrant.revoked_at.is_(None),
    ).exists()
    receipts = db.session.execute(select(
        Handoff.id, Handoff.owner_id, Handoff.created_at, Handoff.revoked_at,
    ).join(Matter, Matter.id == Handoff.matter_id).where(
        Matter.tenant_id == tenant_id,
        or_(Handoff.owner_id == user_id, and_(Handoff.recipient_id == user_id, current_recipient_grant)),
    ).order_by(Handoff.created_at.desc(), Handoff.id.desc()))
    response = {"sent": [], "received": []}
    for receipt_id, owner_id, created_at, revoked_at in receipts:
        response["sent" if owner_id == user_id else "received"].append({
            "id": receipt_id, "created_at": created_at.isoformat(),
            "revoked_at": revoked_at.isoformat() if revoked_at is not None else None,
        })
    db.session.commit()
    return jsonify(response)


@handoffs_bp.get("/<int:receipt_id>")
def get_handoff(receipt_id: int):
    if not _is_id(receipt_id):
        return _not_found()
    user = current_user()
    caller_id, tenant_id = user.id, user.tenant_id
    identity = db.session.execute(select(
        Handoff.watch_run_id, Handoff.matter_id, Handoff.owner_id, Handoff.recipient_id,
        Handoff.owner_grant_id, Handoff.recipient_grant_id,
    ).join(Matter, Matter.id == Handoff.matter_id).where(
        Handoff.id == receipt_id, Matter.tenant_id == tenant_id, Handoff.revoked_at.is_(None),
        or_(Handoff.owner_id == caller_id, Handoff.recipient_id == caller_id),
    )).one_or_none()
    if identity is None:
        return _not_found()
    run_id, matter_id, owner_id, recipient_id, owner_grant_id, recipient_grant_id = identity
    ids = {owner_id, recipient_id}
    users = lock_active_users(tenant_id, ids)
    if len(users) != 2:
        return _not_found()
    matter = lock_matter(matter_id, tenant_id)
    if matter is None or _active_grants(matter_id, ids) != {
        owner_id: owner_grant_id, recipient_id: recipient_grant_id,
    }:
        return _not_found()
    watch = _watch_for_run(run_id, owner_id, tenant_id)
    if watch is None:
        return _not_found()
    tasks = lock_watch_tasks(watch.id)
    sources = lock_authorized_sources(tenant_id, watch.source_document_ids)
    if sources is None or not _matter_covers(matter, sources):
        return _not_found()
    result = _reviewed_result(watch, run_id, tasks, sources)
    if result is None:
        db.session.commit()
        return _not_found()
    created_at = db.session.scalar(select(Handoff.created_at).where(
        Handoff.id == receipt_id, Handoff.revoked_at.is_(None),
    ).with_for_update(read=True))
    if created_at is None:
        return _not_found()
    response = {
        "id": receipt_id, "matter_name": matter.name, "sender": _profile(users[owner_id]),
        "recipient": _profile(users[recipient_id]), "created_at": created_at.isoformat(), "result": result,
    }
    db.session.commit()
    return jsonify(response)


@handoffs_bp.post("/<int:receipt_id>/revoke")
def revoke_handoff(receipt_id: int):
    if not _is_id(receipt_id):
        return _not_found()
    user = current_user()
    owner_id, tenant_id = user.id, user.tenant_id
    if owner_id not in lock_active_users(tenant_id, {owner_id}):
        return _not_found()
    receipt = db.session.scalar(select(Handoff).join(Matter, Matter.id == Handoff.matter_id).where(
        Handoff.id == receipt_id, Matter.tenant_id == tenant_id, Handoff.owner_id == owner_id,
    ).with_for_update(of=Handoff))
    if receipt is None:
        return _not_found()
    if receipt.revoked_at is None:
        receipt.revoked_at = datetime.now(timezone.utc)
    db.session.commit()
    return "", 204
