from dataclasses import dataclass
from itertools import combinations, groupby
from operator import itemgetter
from uuid import uuid4

from ..extensions import db
from ..watches.briefs import apply_replacement, proposal_mode
from ..watches.models import BriefAction, BriefMode, ReportMode
from .evidence import Evidence, Locator
from .item_reports import publish_or_review
from .models import AgentTask, State
from .protocol import (
    BRIEF_TOOLS,
    MAX_MODEL_CALLS,
    MAX_REQUEST_BYTES,
    OPEN_ITEM_TOOLS,
    SUMMARY_INSTRUCTIONS,
    SYSTEM_PROMPT,
    TOOLS,
    Citation,
    Finish,
    ModelResponse,
    ProposePrivateBrief,
    Quiet,
    ReadPassage,
    ReportOpenItems,
    ResearchAction,
    ResearchBatch,
    SearchDocuments,
    encode,
    parse_response,
    render_tools,
)
from .provider import Provider, ProviderError
from .tasks import (
    Lease,
    TaskScope,
    claim,
    lock_claim,
    meeting_work_at,
    renew_lease,
    retry_weekly_failure,
    verified_evidence,
)

_MEETING_UPDATE_TOOLS = [tool for tool in BRIEF_TOOLS if tool["function"]["name"] != "finish"]
_MEETING_INITIAL_TOOLS = [tool for tool in _MEETING_UPDATE_TOOLS if tool["function"]["name"] != "quiet"]


@dataclass(frozen=True)
class Admission:
    step: int
    payload: bytes


@dataclass(frozen=True)
class CitationProof:
    values: list[dict]
    unchanged: bool


def _issued(task: AgentTask, evidence: Evidence) -> dict[str, Locator]:
    return {
        evidence.ref(task.id, locator): locator
        for turn in task.turns if turn["tool"] == "search_documents" for locator in turn["passages"]
    }


def _messages(task: AgentTask, evidence: Evidence, open_items: bool, meeting: bool) -> list[dict]:
    issued = _issued(task, evidence)
    read = {turn["ref"]: issued[turn["ref"]] for turn in task.turns if turn["tool"] == "read_passage"}
    passages = evidence.citable_sections(read) if meeting else evidence.read(read)
    instructions = SYSTEM_PROMPT
    if open_items:
        instructions += (
            "Read current source passages, then use report_open_items with one exact, self-contained excerpt "
            "per relevant item. Never combine open and resolved items in an excerpt. Classify its current "
            "status from the evidence, not a keyword. If the evidence does not settle an item's status, "
            "mark it uncertain; the owner will decide for this digest. Do not use ask_user for that decision. "
            "Use an empty items list if the passages contain no relevant items."
        )
    elif meeting:
        instructions += (
            "In propose_private_brief, copy each quote exactly from a single value in a read_passage "
            "response's sections object. Section names and other metadata are not quotable. "
            "Distinguish what the sources say from your conclusions. "
        )
    else:
        instructions += SUMMARY_INSTRUCTIONS
    if evidence.comparison is not None:
        instructions += (
            " Return only material the standing instruction asks to receive. Do not name or describe "
            "excluded items, even to explain an omission, unless the user asks for that explanation. "
            "Quote source values or document text, not generated field labels."
        )
        if not open_items and (not meeting or "before" in evidence.comparison):
            instructions += " Before using quiet, read relevant passages from each snapshot."
        if "before" in evidence.comparison:
            instructions += (
                " This task follows a change observation. Search and read the before and after passages, "
                "and cite both versions in any change report. Prefix a search with 'before:' or 'after:' to "
                "search only that version, or use the prefix alone to browse."
            )
            if task.steps and task.steps[-1]["outcome"] == "unchanged_citations":
                instructions += (
                    " The last report did not cite a changed value. Cite evidence that differs between "
                    "snapshots, or use quiet if the evidence does not establish a relevant change."
                )
            if meeting:
                instructions += (
                    " Use propose_private_brief for the full replacement brief if the change matters. "
                    "Cite at least one before reference and one after reference you read. "
                    "Otherwise use quiet after reading both versions."
                )
        elif meeting:
            instructions += (
                " This is initial preparation for a meeting. Search and read the after snapshot. "
                "Use propose_private_brief for the initial private brief. Include commitments, decisions "
                "needed and unknowns supported by the evidence; do not describe this as a change report."
            )
        else:
            instructions += " This task follows a weekly observation. Search and read its after snapshot."
    messages = [{"role": "system", "content": instructions}, {"role": "user", "content": task.goal}]
    for step, turns in groupby(task.turns, key=itemgetter("step")):
        exchanges = []
        for turn in turns:
            name = turn["tool"]
            if name == "search_documents":
                args = {"query": turn["query"]}
                output = {"results": [{
                    "ref": evidence.ref(task.id, locator), **evidence.describe(locator),
                } for locator in turn["passages"]]}
            elif name == "read_passage":
                ref = turn["ref"]
                args = {"ref": ref}
                output = {"ref": ref, "sections" if meeting else "text": passages[ref]}
                if "version" in issued[ref]:
                    output.update(evidence.describe(issued[ref]))
            else:
                args, output = {"question": turn["text"]}, {"answer": turn["answer"]}
            exchanges.append((name, args, output))
        messages.extend(render_tools(step, exchanges))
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
        open_items = scope.watch is not None and scope.watch.report_mode == ReportMode.OPEN_ITEMS
        meeting = scope.watch is not None and scope.watch.trigger["kind"] == "meeting"
        tools = OPEN_ITEM_TOOLS if open_items else TOOLS
        if proposal_mode(scope.watch, scope.run) != BriefMode.NONE:
            tools = BRIEF_TOOLS
            if meeting:
                assert evidence.comparison is not None
                tools = _MEETING_UPDATE_TOOLS if "before" in evidence.comparison else _MEETING_INITIAL_TOOLS
        payload = encode({
            "model": model,
            "messages": _messages(task, evidence, open_items, meeting),
            "tools": tools,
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


def _verified_citations(
    task: AgentTask, evidence: Evidence, citations: tuple[Citation, ...], *, check_delta: bool = False,
) -> CitationProof | None:
    read = {turn["ref"] for turn in task.turns if turn["tool"] == "read_passage"}
    issued = _issued(task, evidence)
    if read.isdisjoint(issued) or any(item.ref not in read or item.ref not in issued for item in citations):
        return None
    located = {item.ref: issued[item.ref] for item in citations}
    compares_versions = evidence.comparison is not None and "before" in evidence.comparison
    if compares_versions and {
        locator.get("version") for locator in located.values()
    } != {"before", "after"}:
        return None
    sections = evidence.citable_sections(located)
    verified = []
    unchanged = check_delta and compares_versions
    for item in citations:
        locator = located[item.ref]
        values = sections.get(item.ref, {})
        if unchanged:
            fields = {label for label, text in values.items() if item.quote in text}
            if not fields:
                return None
            unchanged = evidence.comparison_quote_unchanged(locator, item.quote, fields)
        elif not any(item.quote in text for text in values.values()):
            return None
        verified.append({
            "ref": item.ref, "quote": item.quote, "document_id": locator["document_id"], **evidence.describe(locator),
        })
    return CitationProof(verified, unchanged)


def _record_research(task: AgentTask, step: int, evidence: Evidence, action: ResearchAction | ResearchBatch) -> None:
    if isinstance(action, ResearchBatch):
        tool, actions = "research_batch", action.actions
    else:
        tool = "search_documents" if isinstance(action, SearchDocuments) else "read_passage"
        actions = (action,)
    if step >= MAX_MODEL_CALLS:
        _reject(task, step, tool, "budget_exhausted")
        return

    refs = {call.ref for call in actions if isinstance(call, ReadPassage)}
    if refs and not refs.issubset(_issued(task, evidence)):
        _reject(task, step, tool)
        return
    task.turns = [*task.turns, *(
        {"step": step, "tool": "search_documents", "query": call.query, "passages": evidence.search(call.query)}
        if isinstance(call, SearchDocuments) else {"step": step, "tool": "read_passage", "ref": call.ref}
        for call in actions
    )]
    _record(task, step, tool, "ok")


def _apply(scope: TaskScope, step: int, evidence: Evidence, action: ModelResponse) -> None:
    task = scope.task
    open_items = scope.watch is not None and scope.watch.report_mode == ReportMode.OPEN_ITEMS
    meeting = scope.watch is not None and scope.watch.trigger["kind"] == "meeting"
    if isinstance(action, ReportOpenItems):
        tool = "report_open_items"
        proof = _verified_citations(task, evidence, action.items) if open_items else None
        if proof is None or any(
            left["document_id"] == right["document_id"]
            and (left["quote"] in right["quote"] or right["quote"] in left["quote"])
            for left, right in combinations(proof.values, 2)
        ):
            _reject(task, step, tool)
            return
        items = [
            {"status": item.status, "citation": citation}
            for item, citation in zip(action.items, proof.values, strict=True)
        ]
        if failure := publish_or_review(scope, items):
            _reject(task, step, tool, failure)
            return
        _record(task, step, tool, "classified")
        return
    if isinstance(action, Finish):
        tool = "finish"
        if isinstance(action, ProposePrivateBrief):
            tool = "propose_private_brief"
            if proposal_mode(scope.watch, scope.run) == BriefMode.NONE:
                _reject(task, step, tool)
                return
        elif meeting:
            _reject(task, step, tool)
            return
        change_watch = scope.watch is not None and scope.watch.trigger["kind"] == "on_change"
        proof = (
            _verified_citations(task, evidence, action.citations, check_delta=change_watch)
            if not open_items else None
        )
        if proof is None:
            _reject(task, step, tool)
            return
        if proof.unchanged:
            _record(task, step, tool, "unchanged_citations")
            return
        if isinstance(action, ProposePrivateBrief):
            assert scope.run is not None and scope.watch is not None
            proposal = BriefAction(run_id=scope.run.id)
            accepted_at = meeting_work_at(scope) if meeting else None
            if meeting and accepted_at is None:
                return
            if scope.watch.brief_mode == BriefMode.STANDING:
                applied = apply_replacement(scope.run, proposal, "standing", accepted_at=accepted_at)
                if meeting and not applied:
                    _reject(task, step, tool)
                    return
            db.session.add(proposal)
        task.result = {"text": action.text, "citations": proof.values}
        task.release(State.COMPLETED, "finished")
        _record(task, step, tool, "completed")
        return
    if isinstance(action, Quiet):
        if open_items or (meeting and (evidence.comparison is None or "before" not in evidence.comparison)):
            _reject(task, step, "quiet")
            return
        if evidence.comparison is not None:
            issued = _issued(task, evidence)
            seen = {issued[turn["ref"]]["version"] for turn in task.turns if turn["tool"] == "read_passage"}
            if seen != evidence.comparison.keys():
                _reject(task, step, "quiet")
                return
        if meeting and meeting_work_at(scope) is None:
            return
        task.release(State.COMPLETED, "quiet")
        _record(task, step, "quiet", "completed")
        return

    if isinstance(action, (SearchDocuments, ReadPassage, ResearchBatch)):
        _record_research(task, step, evidence, action)
        return
    if step >= MAX_MODEL_CALLS:
        _reject(task, step, "ask_user", "budget_exhausted")
        return
    if meeting and meeting_work_at(scope) is None:
        return
    _append_turn(task, step, "ask_user", "waiting", id=uuid4().hex, text=action.question, answer=None)
    task.release(State.WAITING)


def _publish(lease: Lease, step: int, action: ModelResponse | str) -> bool:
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
            and task.outcome in (
                "provider_error", "invalid_model_response", "invalid_tool_action", "resolved_excerpt_overlap",
            )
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
            action: ModelResponse | str = parse_response(provider.complete(admission.payload))
        except ProviderError:
            action = "provider_error"
        except ValueError:
            action = "invalid_model_response"
        if not _publish(lease, admission.step, action):
            break
    return True
