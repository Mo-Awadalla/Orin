from collections import defaultdict
from uuid import uuid4

from ..extensions import db
from ..watches.models import WatchResolution
from ..watches.resolutions import current_resolutions, remember_resolution
from .models import State
from .protocol import MAX_MODEL_CALLS, MAX_RESULT, ItemStatus
from .tasks import TaskScope, retry_weekly_failure


def publish_or_review(scope: TaskScope, items: list[dict]) -> str | None:
    """Return the failure outcome if a draft cannot proceed."""
    task, run = scope.task, scope.run
    assert run is not None
    quotes: dict[int, set[str]] = defaultdict(set)
    rows = current_resolutions(run.watch_id, run.source_revisions).with_only_columns(
        WatchResolution.document_id, WatchResolution.quote,
    )
    for document_id, quote in db.session.execute(rows):
        quotes[document_id].add(quote)

    remaining = []
    for index, item in enumerate(items):
        citation = item["citation"]
        quote = citation["quote"]
        saved = quotes.get(citation["document_id"], ())
        if any(resolved != quote and resolved in quote for resolved in saved):
            return "resolved_excerpt_overlap"
        if quote not in saved or item.get("owner_open"):
            remaining.append(index)
    possible_quotes = [
        items[index]["citation"]["quote"] for index in remaining if items[index]["status"] != ItemStatus.RESOLVED
    ]
    if len("\n".join(possible_quotes)) > MAX_RESULT:
        return "invalid_tool_action"
    for index in remaining:
        if items[index]["status"] == ItemStatus.UNCERTAIN:
            task.turns = [*task.turns, {
                "tool": "report_open_items", "id": uuid4().hex,
                "items": items, "index": index,
            }]
            task.release(State.WAITING)
            return None

    citations = [items[index]["citation"] for index in remaining if items[index]["status"] == ItemStatus.OPEN]
    if citations:
        task.result = {"text": "\n".join(citation["quote"] for citation in citations), "citations": citations}
    task.release(State.COMPLETED, "finished" if citations else "quiet")


def answer_item_status(scope: TaskScope, status: ItemStatus) -> None:
    task = scope.task
    turn = task.turns[-1]
    items = turn["items"].copy()
    index = turn["index"]
    if status == ItemStatus.RESOLVED:
        assert scope.run is not None
        remember_resolution(scope.run, items[index]["citation"])
    items[index] = {**items[index], "status": status, "owner_open": status == ItemStatus.OPEN}
    task.turns = task.turns[:-1]
    if failure := publish_or_review(scope, items):
        task.release(State.FAILED, failure)
        if task.model_calls < MAX_MODEL_CALLS:
            retry_weekly_failure(scope)
