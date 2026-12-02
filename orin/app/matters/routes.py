from datetime import datetime, timezone
from unicodedata import normalize
from uuid import UUID

from flask import Blueprint, abort, jsonify, make_response, request
from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert

from ..auth import current_user
from ..extensions import db
from ..models import User, UserRole
from ..watches.sources import MAX_SOURCE_DOCUMENTS, lock_source_access_revisions
from .access import lock_active_users, lock_matter, no_store, require_user_bearer
from .models import Matter, MatterGrant, MatterGrantConfirmation

matters_bp = Blueprint("matters", __name__, url_prefix="/api/v1/matters")
matters_bp.before_request(require_user_bearer)
matters_bp.after_request(no_store)


def _lock_admin(target_id: int | None = None) -> tuple[int, dict[int, User]]:
    user = current_user()
    tenant_id, admin_id = user.tenant_id, user.id
    users = lock_active_users(tenant_id, (admin_id,) if target_id is None else (admin_id, target_id))
    admin = users.get(admin_id)
    if admin is None:
        abort(make_response({"error": "Unauthorized"}, 401))
    if admin.role != UserRole.ADMIN:
        abort(make_response({"error": "Forbidden"}, 403))
    return tenant_id, users


def _valid_id(value: object) -> bool:
    return type(value) is int and 1 <= value <= 2_147_483_647


def _not_found():
    return jsonify({"error": "Not found"}), 404


def _source_ids(matter: Matter) -> list[int]:
    return sorted(map(int, matter.source_access_revisions))


def _matter_replay(matter: Matter, source_ids: list[int]):
    if _source_ids(matter) != source_ids:
        return jsonify({"error": "This name is already bound to a different matter scope."}), 409
    return jsonify({"id": matter.id}), 200


@matters_bp.post("")
def create_matter():
    tenant_id, _ = _lock_admin()
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.keys() != {"name", "source_document_ids"}:
        return jsonify({"error": "Send name and source_document_ids."}), 400
    raw_name = data["name"]
    name = normalize("NFC", raw_name.strip()) if isinstance(raw_name, str) else ""
    if not 1 <= len(name) <= 200 or not name.isprintable():
        return jsonify({"error": "Name must contain 1 to 200 printable characters."}), 400
    ids = data["source_document_ids"]
    if (
        not isinstance(ids, list) or not 1 <= len(ids) <= MAX_SOURCE_DOCUMENTS
        or not all(_valid_id(value) for value in ids) or len(set(ids)) != len(ids)
    ):
        return jsonify({"error": f"Choose 1 to {MAX_SOURCE_DOCUMENTS} distinct source document IDs."}), 400
    ids = sorted(ids)
    named = select(Matter).where(Matter.tenant_id == tenant_id, Matter.name == name)
    existing = db.session.scalar(named)
    if existing is not None:
        return _matter_replay(existing, ids)

    revisions = lock_source_access_revisions(tenant_id, ids)
    if revisions is None:
        return _not_found()
    matter_id = db.session.scalar(insert(Matter).values(
        tenant_id=tenant_id, name=name, source_access_revisions=revisions,
    ).on_conflict_do_nothing(index_elements=[Matter.tenant_id, Matter.name]).returning(Matter.id))
    if matter_id is None:
        return _matter_replay(db.session.execute(named).scalar_one(), ids)
    db.session.commit()
    return jsonify({"id": matter_id}), 201


@matters_bp.get("")
def list_matters():
    user = current_user()
    tenant_id, user_id = user.tenant_id, user.id
    active_user = lock_active_users(tenant_id, (user_id,)).get(user_id)
    if active_user is None:
        return jsonify({"error": "Unauthorized"}), 401
    query = (
        select(Matter, MatterGrant.id)
        .outerjoin(MatterGrant, and_(
            MatterGrant.matter_id == Matter.id,
            MatterGrant.user_id == user_id,
            MatterGrant.revoked_at.is_(None),
        ))
        .where(Matter.tenant_id == tenant_id)
        .order_by(Matter.id)
    )
    if active_user.role != UserRole.ADMIN:
        query = query.where(MatterGrant.id.is_not(None))
    return jsonify({"matters": [
        {
            "id": matter.id, "name": matter.name, "source_document_ids": _source_ids(matter),
            "granted": grant_id is not None, "grant_id": grant_id,
        }
        for matter, grant_id in db.session.execute(query)
    ]})


@matters_bp.get("/<int:matter_id>/grants")
def list_grants(matter_id):
    tenant_id, _ = _lock_admin()
    if lock_matter(matter_id, tenant_id) is None:
        return _not_found()
    rows = db.session.execute(
        select(MatterGrant.id, MatterGrant.user_id, User.name, User.email, MatterGrant.revoked_at)
        .join(User, User.id == MatterGrant.user_id)
        .where(MatterGrant.matter_id == matter_id, User.tenant_id == tenant_id)
        .order_by(MatterGrant.id)
    )
    return jsonify({"grants": [{
        "id": grant_id, "user_id": user_id, "name": name, "email": email,
        "revoked_at": revoked_at.isoformat() if revoked_at is not None else None,
    } for grant_id, user_id, name, email, revoked_at in rows]})


@matters_bp.post("/<int:matter_id>/grants")
def create_grant(matter_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.keys() != {"user_id"} or not _valid_id(data["user_id"]):
        _lock_admin()
        return jsonify({"error": "Send a valid user_id."}), 400
    user_id = data["user_id"]
    tenant_id, users = _lock_admin(user_id)
    key = request.headers.get("Idempotency-Key")
    try:
        if key is None or str(UUID(key)) != key:
            raise ValueError
    except ValueError:
        return jsonify({"error": "Idempotency-Key must be a canonical UUID."}), 400
    if lock_matter(matter_id, tenant_id, exclusive=True) is None:
        return _not_found()

    confirmed = db.session.execute(
        select(MatterGrant.id, MatterGrant.user_id)
        .join(MatterGrantConfirmation, MatterGrantConfirmation.grant_id == MatterGrant.id)
        .where(MatterGrantConfirmation.matter_id == matter_id, MatterGrantConfirmation.key == key)
    ).one_or_none()
    if confirmed is not None:
        grant_id, confirmed_user_id = confirmed
        if confirmed_user_id != user_id:
            return jsonify({"error": "This confirmation is bound to a different user."}), 409
        return jsonify({"id": grant_id}), 200
    if user_id not in users:
        return _not_found()

    grant_id = db.session.scalar(select(MatterGrant.id).where(
        MatterGrant.matter_id == matter_id, MatterGrant.user_id == user_id, MatterGrant.revoked_at.is_(None),
    ))
    status = 200
    if grant_id is None:
        grant = MatterGrant(
            matter_id=matter_id, user_id=user_id, granted_by=current_user().id, granted_at=datetime.now(timezone.utc),
        )
        db.session.add(grant)
        db.session.flush()
        grant_id = grant.id
        status = 201
    db.session.add(MatterGrantConfirmation(matter_id=matter_id, key=key, grant_id=grant_id))
    db.session.commit()
    return jsonify({"id": grant_id}), status


@matters_bp.post("/<int:matter_id>/grants/<int:grant_id>/revoke")
def revoke_grant(matter_id, grant_id):
    grant_scope = (MatterGrant.id == grant_id, MatterGrant.matter_id == matter_id)
    target_id = db.session.scalar(
        select(MatterGrant.user_id).join(Matter, Matter.id == MatterGrant.matter_id)
        .where(*grant_scope, Matter.tenant_id == current_user().tenant_id)
    )
    tenant_id, _ = _lock_admin(target_id)
    if target_id is None or lock_matter(matter_id, tenant_id, exclusive=True) is None:
        return _not_found()
    grant = db.session.scalar(select(MatterGrant).where(*grant_scope))
    if grant is None:
        return _not_found()
    if grant.revoked_at is None:
        grant.revoked_at = datetime.now(timezone.utc)
    db.session.commit()
    return "", 204
