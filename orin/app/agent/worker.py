from dataclasses import dataclass
from uuid import uuid4

from ..extensions import db
from ..watches.briefs import apply_replacement, proposal_mode
from ..watches.models import BriefAction, BriefMode
from .evidence import Evidence, Locator
from .models import AgentTask, State
from .protocol import (
    BRIEF_TOOLS,
    MAX_MODEL_CALLS,
    MAX_REQUEST_BYTES,
    SYSTEM_PROMPT,
    TOOLS,
    Action,
    AskUser,
    Finish,
    ProposePrivateBrief,
    Quiet,
    ReadPassage,
    SearchDocuments,
    encode,
    parse_action,
    render_tool,
)
from .provider import Provider, ProviderError
from .tasks import Lease, TaskScope, claim, lock_claim, renew_lease, retry_weekly_failure, verified_evidence


@dataclass(frozen=True)
class Admission:
    step: int
    payload: bytes


def _issued(task: AgentTask, evidence: Evidence) -> dict[str, Locator]:
    return {
        evidence.ref(task.id, locator): locator
        for turn in task.turns if turn["tool"] == "search_documents" for locator in turn["passages"]
    }


def _messages(task: AgentTask, evidence: Evidence) -> list[dict]:
    issued = _issued(task, evidence)
    texts = evidence.read({
        turn["ref"]: issued[turn["ref"]] for turn in task.turns if turn["tool"] == "read_passage"
    })
    instructions = SYSTEM_PROMPT
    if evidence.comparison is not None:
        instructions += (
            " Return only material the standing instruction asks to receive. Do not name or describe "
            "excluded items, even to explain an omission, unless the user asks for that explanation. "
            "Quote source values or document text, not generated field labels. "
            "Before using quiet, read relevant passages from each snapshot."
        )
        if "before" in evidence.comparison:
            instructions += (
                " This task follows a change observation. Search and read the before and after passages, "
                "and cite both versions in any change report. Prefix a search with 'before:' or 'after:' to "
                "search only that version, or use the prefix alone to browse."
            )
        else:
            instructions += " This task follows a weekly observation. Search and read its after snapshot."
    messages = [{"role": "system", "content": instructions}, {"role": "user", "content": task.goal}]
    for turn in task.turns:
        name = turn["tool"]
        if name == "search_documents":
            args = {"query": turn["query"]}
            output = {"results": [{
                "ref": evidence.ref(task.id, locator), **evidence.describe(locator),
            } for locator in turn["passages"]]}
        elif name == "read_passage":
            ref = turn["ref"]
            args, output = {"ref": ref}, {"ref": ref, "text": texts[ref]}
            if "version" in issued[ref]:
                output.update(evidence.describe(issued[ref]))
        else:
            args, output = {"question": turn["text"]}, {"answer": turn["answer"]}
        messages.extend(render_tool(turn["step"], name, args, output))
    return messages


def _admit(lease: Lease, model: str) -> Admission | None:
    with db.session.begin():
        scope = lock_claim(lease)
        if scope is None or (evidence := verified_evidence(scope)) is None:
            return None
        task = scope.task
        if task.model_calls >= MAX_MODEL_CALLS:
            task.release(State.FAILED, "budget_exhausted")
            return None
        payload = encode({
            "model": model,
            "messages": _messages(task, evidence),
            "tools": TOOLS if proposal_mode(scope.watch, scope.run) == BriefMode.NONE else BRIEF_TOOLS,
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


def _apply(scope: TaskScope, step: int, evidence: Evidence, action: Action) -> None:
    task = scope.task
    if isinstance(action, Finish):
        tool = "finish"
        if isinstance(action, ProposePrivateBrief):
            tool = "propose_private_brief"
            if proposal_mode(scope.watch, scope.run) == BriefMode.NONE:
                _reject(task, step, tool)
                return
        read = {turn["ref"] for turn in task.turns if turn["tool"] == "read_passage"}
        issued = _issued(task, evidence)
        if any(citation.ref not in read or citation.ref not in issued for citation in action.citations):
            _reject(task, step, tool)
            return
        located = {item.ref: issued[item.ref] for item in action.citations}
        if evidence.comparison is not None and "before" in evidence.comparison and {
            locator.get("version") for locator in located.values()
        } != {"before", "after"}:
            _reject(task, step, tool)
            return
        segments = evidence.citable_segments(located)
        if any(not any(citation.quote in text for text in segments.get(citation.ref, ()))
               for citation in action.citations):
            _reject(task, step, tool)
            return
        citations = []
        for citation in action.citations:
            locator = located[citation.ref]
            citations.append({
                "ref": citation.ref, "quote": citation.quote, "document_id": locator["document_id"],
                **evidence.describe(locator),
            })
        task.result = {"text": action.text, "citations": citations}
        task.release(State.COMPLETED, "finished")
        _record(task, step, tool, "completed")
        if isinstance(action, ProposePrivateBrief):
            assert scope.run is not None and scope.watch is not None
            proposal = BriefAction(run_id=scope.run.id)
            db.session.add(proposal)
            if scope.watch.brief_mode == BriefMode.STANDING:
                apply_replacement(scope.run, proposal, "standing")
        return
    if isinstance(action, Quiet):
        if evidence.comparison is not None:
            issued = _issued(task, evidence)
            seen = {issued[turn["ref"]]["version"] for turn in task.turns if turn["tool"] == "read_passage"}
            if seen != evidence.comparison.keys():
                _reject(task, step, "quiet")
                return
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
        passages = evidence.search(action.query)
        _append_turn(task, step, tool, query=action.query, passages=passages)
    elif isinstance(action, ReadPassage):
        if action.ref not in _issued(task, evidence):
            _reject(task, step, tool)
        else:
            _append_turn(task, step, tool, ref=action.ref)
    elif isinstance(action, AskUser):
        _append_turn(task, step, tool, "waiting", id=uuid4().hex, text=action.question, answer=None)
        task.release(State.WAITING)


def _publish(lease: Lease, step: int, action: Action | str) -> bool:
    with db.session.begin():
        scope = lock_claim(lease)
        if scope is None:
            return False
        task = scope.task
        if task.model_calls != step or (task.steps and task.steps[-1]["step"] >= step):
            return False
        evidence = verified_evidence(scope)
        if evidence is None:
            return False
        if isinstance(action, str):
            _reject(task, step, "model", action)
        else:
            _apply(scope, step, evidence, action)
        if (
            task.state == State.FAILED and step < MAX_MODEL_CALLS
            and task.outcome in ("provider_error", "invalid_model_response", "invalid_tool_action")
        ):
            retry_weekly_failure(scope)
        if (
            task.state == State.COMPLETED and scope.watch is not None and scope.run is not None
            and scope.watch.pending_run_id == scope.run.id
        ):
            assert evidence.comparison is not None
            scope.watch.prior_snapshot = evidence.comparison["after"]
            scope.watch.pending_run_id = None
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
