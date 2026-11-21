import json
from uuid import uuid4

from flask import Blueprint, jsonify, request

from ..auth import authenticate_request, current_user
from ..extensions import db
from .evidence import lock_owner, lock_sources, versions
from .models import AgentTask, State
from .protocol import MAX_ANSWER, MAX_API_BYTES, MAX_GOAL, MAX_SOURCES, valid_text
from .tasks import lock_task, verified_sources


agent_bp = Blueprint("agent", __name__)


def _error(message: str, status: int):
    return jsonify({"error": message}), status


@agent_bp.before_request
def _require_owner_identity():
    if not request.headers.get("Authorization", "").lower().startswith("bearer ") or "api_key" in request.args:
        return _error("User bearer token required", 401)
    error = authenticate_request()
    if error:
        return error
    if current_user() is None:
        return _error("User authentication required", 401)
    if db.engine.dialect.name != "postgresql":
        return _error("Agent tasks require PostgreSQL", 503)
    return None


@agent_bp.after_request
def _prevent_caching(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def _is_id(value: object) -> bool:
    return isinstance(value, str) and len(value) == 32 and all(ch in "0123456789abcdef" for ch in value)


def _body(*fields) -> dict | None:
    if not request.is_json:
        return None
    raw = request.stream.read(MAX_API_BYTES + 1)
    if len(raw) > MAX_API_BYTES:
        return None
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return payload if isinstance(payload, dict) and payload.keys() == set(fields) else None


def _owned_task(task_id: str) -> AgentTask | None:
    if not _is_id(task_id):
        return None
    user = current_user()
    task = lock_task(task_id, AgentTask.owner_id == user.id, AgentTask.tenant_id == user.tenant_id)
    if task is None or not lock_owner(task.owner_id, task.tenant_id):
        return None
    return task


@agent_bp.post("/tasks")
def create_task():
    payload = _body("goal", "source_document_ids")
    if payload is None or not valid_text(payload["goal"], MAX_GOAL):
        return _error("Expected a valid goal and source_document_ids", 400)
    ids = payload["source_document_ids"]
    if (not isinstance(ids, list) or not 1 <= len(ids) <= MAX_SOURCES
            or any(type(doc_id) is not int or not 1 <= doc_id <= 2_147_483_647 for doc_id in ids)
            or len(ids) != len(set(ids))):
        return _error("Expected distinct integer source_document_ids", 400)
    user = current_user()
    if not lock_owner(user.id, user.tenant_id):
        return _error("User authentication required", 401)
    sources = lock_sources(user.tenant_id, ids)
    if len(sources) != len(ids):
        return _error("One or more selected documents were not found", 404)
    if not all(source.eligible for source in sources.values()):
        return _error("Selected documents must be processed, scan-clean and readable", 409)
    task = AgentTask(
        id=uuid4().hex, owner_id=user.id, tenant_id=user.tenant_id, goal=payload["goal"],
        source_versions=versions(sources), state=State.QUEUED, turns=[], steps=[],
    )
    db.session.add(task)
    response = task.view()
    db.session.commit()
    return jsonify(response), 201


@agent_bp.get("/tasks/<task_id>")
def get_task(task_id: str):
    task = _owned_task(task_id)
    if task is None:
        return _error("Task not found", 404)
    verified_sources(task)
    response = task.view()
    db.session.commit()
    return jsonify(response)


@agent_bp.post("/tasks/<task_id>/answer")
def answer_task(task_id: str):
    payload = _body("question_id", "answer")
    if payload is None or not _is_id(payload["question_id"]) or not valid_text(payload["answer"], MAX_ANSWER):
        return _error("Expected a valid question_id and answer", 400)
    task = _owned_task(task_id)
    if task is None:
        return _error("Task not found", 404)
    scope = verified_sources(task)
    pending = task.pending_question()
    if scope is None or pending is None or pending["id"] != payload["question_id"]:
        db.session.commit()
        return _error("The question is no longer pending", 409)
    task.turns = [*task.turns[:-1], {**task.turns[-1], "answer": payload["answer"]}]
    task.release(State.QUEUED)
    response = task.view()
    db.session.commit()
    return jsonify(response), 202


@agent_bp.post("/tasks/<task_id>/sources/<int:document_id>/revoke")
def revoke_source(task_id: str, document_id: int):
    task = _owned_task(task_id)
    if task is None or str(document_id) not in task.source_versions:
        return _error("Task source not found", 404)
    task.source_versions = {**task.source_versions, str(document_id): None}
    task.block()
    db.session.commit()
    return "", 204
