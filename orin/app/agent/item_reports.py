from uuid import uuid4

from .models import AgentTask, State
from .protocol import ItemStatus


def publish_or_review(task: AgentTask, items: list[dict]) -> None:
    for index, item in enumerate(items):
        if item["status"] == ItemStatus.UNCERTAIN:
            task.turns = [*task.turns, {
                "tool": "report_open_items", "id": uuid4().hex,
                "items": items, "index": index,
            }]
            task.release(State.WAITING)
            return

    citations = [item["citation"] for item in items if item["status"] == ItemStatus.OPEN]
    if citations:
        task.result = {"text": "\n".join(citation["quote"] for citation in citations), "citations": citations}
    task.release(State.COMPLETED, "finished" if citations else "quiet")


def answer_item_status(task: AgentTask, status: ItemStatus) -> None:
    turn = task.turns[-1]
    items = turn["items"].copy()
    index = turn["index"]
    items[index] = {**items[index], "status": status}
    task.turns = task.turns[:-1]
    publish_or_review(task, items)
