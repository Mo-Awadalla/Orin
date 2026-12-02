import json

from flask import Blueprint, jsonify, request

from ..auth import authenticate_request, current_user
from ..extensions import db
from ..watches.briefs import apply_replacement, proposal_mode
from ..watches.models import BriefAction, BriefMode, ReportMode
from .evidence import lock_owner, lock_sources, versions
from .item_reports import answer_item_status
from .models import AgentTask, State
from .protocol import MAX_ANSWER, MAX_API_BYTES, MAX_GOAL, MAX_SOURCES, ItemStatus, valid_text
from .tasks import TaskScope, block_task, enqueue_task, lock_task, task_view, verified_evidence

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


def _owned_task(task_id: str) -> TaskScope | None:
    if not _is_id(task_id):
        return None
    user = current_user()
    scope = lock_task(task_id, AgentTask.owner_id == user.id, AgentTask.tenant_id == user.tenant_id)
    return scope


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
    task = enqueue_task(user.id, user.tenant_id, payload["goal"], versions(sources))
    response = task.view()
    db.session.commit()
    return jsonify(response), 201


@agent_bp.get("/tasks/<task_id>")
def get_task(task_id: str):
    scope = _owned_task(task_id)
    if scope is None:
        return _error("Task not found", 404)
    response = task_view(scope)
    db.session.commit()
    return jsonify(response)


@agent_bp.post("/tasks/<task_id>/answer")
def answer_task(task_id: str):
    payload = _body("question_id", "answer")
    if payload is None or not _is_id(payload["question_id"]) or not valid_text(payload["answer"], MAX_ANSWER):
        return _error("Expected a valid question_id and answer", 400)
    scope = _owned_task(task_id)
    if scope is None:
        return _error("Task not found", 404)
    task = scope.task
    evidence = verified_evidence(scope)
    pending = task.pending_question()
    if evidence is None or pending is None or pending["id"] != payload["question_id"]:
        db.session.commit()
        return _error("The question is no longer pending", 409)
    if pending.get("kind") == "item_status":
        if scope.watch is None or scope.watch.report_mode != ReportMode.OPEN_ITEMS:
            return _error("The watch no longer accepts item status decisions", 409)
        if payload["answer"] not in (ItemStatus.OPEN, ItemStatus.RESOLVED):
            return _error("Choose open or resolved for this digest", 400)
        answer_item_status(scope, ItemStatus(payload["answer"]))
    else:
        task.turns = [*task.turns[:-1], {**task.turns[-1], "answer": payload["answer"]}]
        task.release(State.QUEUED)
    response = task.view()
    db.session.commit()
    return jsonify(response), 202


@agent_bp.post("/tasks/<task_id>/approve-brief")
def approve_brief(task_id: str):
    if request.stream.read(1):
        return _error("Approval takes no replacement or other arguments", 400)
    scope = _owned_task(task_id)
    if scope is None or proposal_mode(scope.watch, scope.run) != BriefMode.PROPOSE:
        return _error("Brief proposal not found", 404)
    action = db.session.get(BriefAction, scope.run.id)
    if action is None:
        return _error("Brief proposal not found", 404)
    evidence = verified_evidence(scope)
    if scope.task.state != State.COMPLETED or scope.task.result is None:
        db.session.commit()
        return _error("Brief proposal not found", 404)
    if evidence is None or (
        action.revision is None and not apply_replacement(scope.run, action, "one_time")
    ):
        db.session.commit()
        return _error("The proposal evidence or base brief has changed", 409)
    db.session.commit()
    return "", 204


@agent_bp.post("/tasks/<task_id>/sources/<int:document_id>/revoke")
def revoke_source(task_id: str, document_id: int):
    scope = _owned_task(task_id)
    if scope is None or str(document_id) not in scope.task.source_versions:
        return _error("Task source not found", 404)
    if scope.run is None:
        scope.task.source_versions = {**scope.task.source_versions, str(document_id): None}
    block_task(scope)
    db.session.commit()
    return "", 204
