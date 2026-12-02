from collections.abc import Collection

from flask import jsonify, request
from sqlalchemy import select

from ..auth import authenticate_request, current_user
from ..extensions import db
from ..models import User
from .models import Matter


def require_user_bearer():
    if "api_key" in request.args or not request.headers.get("Authorization", "").lower().startswith("bearer "):
        return jsonify({"error": "User bearer token required"}), 401
    error = authenticate_request()
    if error is not None:
        return error
    if current_user() is None:
        return jsonify({"error": "User bearer token required"}), 401


def no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def lock_active_users(tenant_id: int, user_ids: Collection[int]) -> dict[int, User]:
    if not user_ids:
        return {}
    users = db.session.scalars(
        select(User).where(User.tenant_id == tenant_id, User.id.in_(user_ids), User.is_active.is_(True))
        .order_by(User.id).with_for_update(read=True).execution_options(populate_existing=True)
    )
    return {user.id: user for user in users}


def lock_matter(matter_id: int, tenant_id: int, *, exclusive: bool = False) -> Matter | None:
    return db.session.scalar(
        select(Matter).where(Matter.id == matter_id, Matter.tenant_id == tenant_id)
        .with_for_update(read=not exclusive).execution_options(populate_existing=True)
    )
