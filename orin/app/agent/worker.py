from dataclasses import dataclass
from uuid import uuid4

from ..extensions import db
from .evidence import Locator, Source, lock_owner, passage_ref, read_passages, search_passages
from .models import AgentTask, State
from .protocol import (
    MAX_MODEL_CALLS,
    MAX_REQUEST_BYTES,
    SYSTEM_PROMPT,
    TOOLS,
    Action,
    AskUser,
    Finish,
    Quiet,
    ReadPassage,
    SearchDocuments,
    encode,
    parse_action,
    render_tool,
)
from .provider import Provider, ProviderError
from .tasks import Lease, claim, lock_claim, renew_lease, verified_sources


@dataclass(frozen=True)
class Admission:
    step: int
    payload: bytes


def _worker_sources(task: AgentTask) -> dict[int, Source] | None:
    if not lock_owner(task.owner_id, task.tenant_id):
        task.block()
        return None
    return verified_sources(task)


def _issued(task: AgentTask, sources: dict[int, Source]) -> dict[str, Locator]:
    return {
        passage_ref(task.id, sources, locator): locator
        for turn in task.turns if turn["tool"] == "search_documents" for locator in turn["passages"]
    }


def _messages(task: AgentTask, sources: dict[int, Source]) -> list[dict]:
    issued = _issued(task, sources)
    texts = read_passages(task.tenant_id, {
        turn["ref"]: issued[turn["ref"]] for turn in task.turns if turn["tool"] == "read_passage"
    })
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": task.goal}]
    for turn in task.turns:
        name = turn["tool"]
        if name == "search_documents":
            args = {"query": turn["query"]}
            output = {"results": [{
                "ref": passage_ref(task.id, sources, locator), "name": sources[locator["document_id"]].name,
            } for locator in turn["passages"]]}
        elif name == "read_passage":
            ref = turn["ref"]
            args, output = {"ref": ref}, {"ref": ref, "text": texts[ref]}
        else:
            args, output = {"question": turn["text"]}, {"answer": turn["answer"]}
        messages.extend(render_tool(turn["step"], name, args, output))
    return messages


def _admit(lease: Lease, model: str) -> Admission | None:
    with db.session.begin():
        task = lock_claim(lease)
        if task is None or (sources := _worker_sources(task)) is None:
            return None
        if task.model_calls >= MAX_MODEL_CALLS:
            task.release(State.FAILED, "budget_exhausted")
            return None
        payload = encode({
            "model": model,
            "messages": _messages(task, sources),
            "tools": TOOLS,
            "tool_choice": "required",
            "parallel_tool_calls": False,
            "n": 1,
            "stream": False,
            "max_tokens": 2_400,
        }).encode("utf-8")
        if len(payload) > MAX_REQUEST_BYTES:
            task.release(State.FAILED, "request_too_large")
            return None
        task.model_calls += 1
        renew_lease(task)
        return Admission(task.model_calls, payload)


def _record(task: AgentTask, step: int, tool: str, outcome: str) -> None:
    task.steps = [*task.steps, {"step": step, "tool": tool, "outcome": outcome}]


def _append_turn(task: AgentTask, step: int, tool: str, outcome: str = "ok", **fields) -> None:
    task.turns = [*task.turns, {"step": step, "tool": tool, **fields}]
    _record(task, step, tool, outcome)


def _reject(task: AgentTask, step: int, tool: str, reason: str = "invalid_tool_action") -> None:
    task.release(State.FAILED, reason)
    _record(task, step, tool, "rejected")


def _apply(task: AgentTask, step: int, sources: dict[int, Source], action: Action) -> None:
    if isinstance(action, Finish):
        read = {turn["ref"] for turn in task.turns if turn["tool"] == "read_passage"}
        if any(citation.ref not in read for citation in action.citations):
            _reject(task, step, "finish")
            return
        issued = _issued(task, sources)
        texts = read_passages(task.tenant_id, {item.ref: issued[item.ref] for item in action.citations})
        if any(citation.quote not in texts.get(citation.ref, "") for citation in action.citations):
            _reject(task, step, "finish")
            return
        citations = []
        for citation in action.citations:
            doc_id = issued[citation.ref]["document_id"]
            citations.append({
                "ref": citation.ref, "quote": citation.quote, "document_id": doc_id, "name": sources[doc_id].name,
            })
        task.result = {"text": action.text, "citations": citations}
        task.release(State.COMPLETED, "finished")
        _record(task, step, "finish", "completed")
        return
    if isinstance(action, Quiet):
        task.release(State.COMPLETED, "quiet")
        _record(task, step, "quiet", "completed")
        return

    if isinstance(action, SearchDocuments):
        tool = "search_documents"
    elif isinstance(action, ReadPassage):
        tool = "read_passage"
    else:
        tool = "ask_user"
    if step >= MAX_MODEL_CALLS:
        _reject(task, step, tool, "budget_exhausted")
    elif isinstance(action, SearchDocuments):
        passages = search_passages(task.tenant_id, sources, action.query)
        _append_turn(task, step, tool, query=action.query, passages=passages)
    elif isinstance(action, ReadPassage):
        if action.ref not in _issued(task, sources):
            _reject(task, step, tool)
        else:
            _append_turn(task, step, tool, ref=action.ref)
    elif isinstance(action, AskUser):
        _append_turn(task, step, tool, "waiting", id=uuid4().hex, text=action.question, answer=None)
        task.release(State.WAITING)


def _publish(lease: Lease, step: int, action: Action | str) -> bool:
    with db.session.begin():
        task = lock_claim(lease)
        if task is None or task.model_calls != step or (task.steps and task.steps[-1]["step"] >= step):
            return False
        sources = _worker_sources(task)
        if sources is None:
            return False
        if isinstance(action, str):
            _reject(task, step, "model", action)
        else:
            _apply(task, step, sources, action)
        return task.state == State.RUNNING


def work_one(provider: Provider) -> bool:
    lease = claim()
    if lease is None:
        return False
    while admission := _admit(lease, provider.model):
        try:
            action: Action | str = parse_action(provider.complete(admission.payload))
        except ProviderError:
            action = "provider_error"
        except ValueError:
            action = "invalid_model_response"
        if not _publish(lease, admission.step, action):
            break
    return True
